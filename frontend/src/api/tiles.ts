import { cellToBoundary } from 'h3-js';
import type { TileResponse } from './types';

export const EMPTY_FC: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: [] };

function toHex(cell: number): string { return '0' + cell.toString(16); }

export function aggregateToGeoJSON(tile: TileResponse): GeoJSON.Feature[] {
  if (tile.mode !== 'aggregate' || !tile.cells) return [];
  return tile.cells.flatMap((c) => {
    try {
      const ring = cellToBoundary(toHex(c.cell), true).map(([lat, lng]) => [lng, lat]);
      if (ring.length < 3) return [];
      ring.push(ring[0]);
      return [{
        type: 'Feature',
        geometry: { type: 'Polygon', coordinates: [ring] },
        properties: { n: c.total },
      }];
    } catch { return []; }
  });
}
