/** 事件瓦片 JSON 类型（与 OpenAPI 契约对齐，后续叠加时使用）。 */
export interface TileCellItem {
  cell: number; resolution: number; lng: number; lat: number;
  total: number; types: Record<string, number>;
}
export interface EventItem {
  event_id: number; type_code: string; source: string; status: string;
  lng: number; lat: number; score: number;
  report_count: number; confirm_count: number; deny_count: number;
  occurred_at: string; created_at: string; expire_at: string;
  on_route: boolean; needs_verification: boolean; weak_expose: boolean;
  distance_m: number; metadata: Record<string, unknown> | null;
}
export type TileResponse =
  | { z: number; x: number; y: number; mode: 'aggregate'; resolution: number; cells: TileCellItem[] }
  | { z: number; x: number; y: number; mode: 'detail'; count: number; items: EventItem[] };
