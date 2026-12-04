import { useEffect, useRef, useState } from 'react';
import maplibregl from 'maplibre-gl';
import type { Map as MLMap } from 'maplibre-gl';
import { aggregateToGeoJSON, EMPTY_FC } from './api/tiles';
import type { TileResponse } from './api/types';

const BASEMAP_URL = 'https://tiles.openfreemap.org/styles/liberty';

function tileY(lat: number, z: number): number {
  const n = 2 ** z;
  const rad = (lat * Math.PI) / 180;
  return ((1 - Math.asinh(Math.tan(rad)) / Math.PI) / 2) * n;
}

async function fetchAggregates(map: MLMap): Promise<GeoJSON.Feature[]> {
  const zoom = map.getZoom();
  const z = Math.max(4, Math.min(12, Math.floor(zoom) + 1));
  const b = map.getBounds();
  const n = 2 ** z;
  const x0 = Math.floor(((b.getWest() + 180) / 360) * n);
  const x1 = Math.floor(((b.getEast() + 180) / 360) * n);
  const y0 = Math.floor(tileY(b.getNorth(), z));
  const y1 = Math.floor(tileY(b.getSouth(), z));
  const tiles: [number, number, number][] = [];
  for (let x = Math.max(0, x0); x <= Math.min(x1, x0 + 6); x++)
    for (let y = Math.max(0, y0); y <= Math.min(y1, y0 + 3); y++)
      if (tiles.length < 30) tiles.push([z, x, y]);
  const results = await Promise.all(tiles.map(([tz, tx, ty]) =>
    fetch(`/v1/tiles/${tz}/${tx}/${ty}`)
      .then(r => (r.ok ? r.json() : null))
      .catch(() => null)
  ));
  return results.flatMap(t => (t ? aggregateToGeoJSON(t as TileResponse) : []));
}

export default function App() {
  const containerRef = useRef<HTMLDivElement>(null);
  const mapRef = useRef<MLMap | null>(null);
  const [, setCount] = useState(0);

  useEffect(() => {
    if (!containerRef.current || mapRef.current) return;
    const map = new maplibregl.Map({
      container: containerRef.current,
      style: BASEMAP_URL,
      center: [116.42, 39.93],
      zoom: 11,
    });
    mapRef.current = map;
    (window as unknown as Record<string, unknown>).map = map;

    const refresh = async () => {
      const features = await fetchAggregates(map);
      const src = map.getSource('event-aggregate') as
        | { setData: (d: GeoJSON.FeatureCollection) => void }
        | undefined;
      if (src) {
        src.setData({ type: 'FeatureCollection', features });
        setCount(features.length);
      }
    };

    map.on('load', async () => {
      map.addSource('event-aggregate', { type: 'geojson', data: EMPTY_FC });
      map.addLayer({
        id: 'event-hex',
        type: 'fill',
        source: 'event-aggregate',
        paint: {
          // Liberty 风格配色：暖调琥珀，从淡棕到珊瑚红
          'fill-color': [
            'interpolate', ['linear'], ['get', 'n'],
            1,  'rgba(233,172,119,0.15)',
            10, 'rgba(233,172,119,0.30)',
            30, 'rgba(252,136,136,0.50)',
            60, 'rgba(200,80,50,0.65)',
          ],
          'fill-outline-color': 'rgba(180,120,70,0.35)',
        },
        maxzoom: 13,
      });
      refresh();
    });

    map.on('moveend', () => {
      clearTimeout((map as unknown as { _t?: ReturnType<typeof setTimeout> })._t);
      (map as unknown as { _t?: ReturnType<typeof setTimeout> })._t = setTimeout(refresh, 150);
    });

    return () => { map.remove(); mapRef.current = null; };
  }, []);

  return (
    <div className="relative h-screen w-full">
      <div className="absolute inset-0">
        <div ref={containerRef} className="h-full w-full" />
      </div>
    </div>
  );
}
