/**
 * Concrete MapLibre GL JS implementation of the {@link MapProvider} seam.
 *
 * Used when a vector style URL is provided (e.g. MapTiler `style.json`). Falls
 * back to the Leaflet provider when no style URL is available.
 */
import {
  Map as MapLibreMap,
  Marker,
  NavigationControl,
  setWorkerUrl,
  type LngLatLike,
} from 'maplibre-gl'
// Emit MapLibre's worker as a same-origin asset. Without this MapLibre derives
// the worker URL from `import.meta.url`, which resolves next to the bundled app
// chunk and 404s; bundlers do not copy the worker automatically.
import maplibreWorkerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url'
import 'maplibre-gl/dist/maplibre-gl.css'

import type {
  GeoPoint,
  MapInstance,
  MapProvider,
  MapRenderOptions,
  MapTrack,
} from '@/composables/useMapProvider'
import { themeColor } from '@/lib/themeColor'

export interface MapLibreMapProviderConfig {
  /** Full MapLibre style URL (e.g. https://api.maptiler.com/maps/<id>/style.json?key=...). */
  styleUrl?: string
  /** Attribution is usually inside the style; keep optional override. */
  attribution?: string
  trackColor?: string
}

const DEFAULT_TRACK_COLOR = themeColor('--color-brand')
const START_MARKER_COLOR = themeColor('--color-goal')
const FINISH_MARKER_COLOR = themeColor('--color-hr')

// Same-origin worker keeps the default `script-src 'self'` CSP sufficient; a
// blob or data worker would need `worker-src blob:`.
setWorkerUrl(maplibreWorkerUrl)

function toLngLat(p: GeoPoint): LngLatLike {
  return [p.lng, p.lat]
}

function boundsFromTrack(track: MapTrack): [[number, number], [number, number]] | null {
  const pts = [...track.points]
  if (track.start) pts.push(track.start)
  if (track.finish) pts.push(track.finish)
  const first = pts[0]
  if (!first) return null
  let minLat = first.lat
  let maxLat = first.lat
  let minLng = first.lng
  let maxLng = first.lng
  for (const p of pts) {
    if (p.lat < minLat) minLat = p.lat
    if (p.lat > maxLat) maxLat = p.lat
    if (p.lng < minLng) minLng = p.lng
    if (p.lng > maxLng) maxLng = p.lng
  }
  return [
    [minLng, minLat],
    [maxLng, maxLat],
  ]
}

function makeCircleMarkerElement(color: string): HTMLElement {
  const el = document.createElement('div')
  el.style.width = '14px'
  el.style.height = '14px'
  el.style.borderRadius = '9999px'
  el.style.border = '3px solid #ffffff'
  el.style.backgroundColor = color
  el.style.boxSizing = 'border-box'
  return el
}

export function createMapLibreMapProvider(config: MapLibreMapProviderConfig = {}): MapProvider {
  const styleUrl = config.styleUrl?.trim()
  const trackColor = config.trackColor ?? DEFAULT_TRACK_COLOR

  if (!styleUrl) {
    throw new Error('createMapLibreMapProvider requires a styleUrl')
  }

  return {
    name: 'maplibre',
    mount(target: HTMLElement, options: MapRenderOptions): MapInstance {
      const interactive = options.interactive ?? true
      const map: MapLibreMap = new MapLibreMap({
        container: target,
        style: styleUrl,
        attributionControl: { compact: false },
        interactive,
      })

      if (interactive) {
        map.addControl(new NavigationControl({ showCompass: false }), 'top-right')
      }

      let markers: Marker[] = []
      let currentTrack: MapTrack = options.track

      const removeTrackLayers = (): void => {
        if (map.getLayer('endurain-route-line')) map.removeLayer('endurain-route-line')
        if (map.getSource('endurain-route')) map.removeSource('endurain-route')
      }

      const setTrack = (track: MapTrack): void => {
        currentTrack = track
        for (const m of markers) m.remove()
        markers = []

        const coords = track.points.map((p) => [p.lng, p.lat])

        if (map.getStyle()) {
          removeTrackLayers()
          map.addSource('endurain-route', {
            type: 'geojson',
            data: {
              type: 'Feature',
              properties: {},
              geometry: {
                type: 'LineString',
                coordinates: coords,
              },
            },
          })
          map.addLayer({
            id: 'endurain-route-line',
            type: 'line',
            source: 'endurain-route',
            paint: {
              'line-color': trackColor,
              'line-width': 4,
            },
          })
        }
      }

      const updateMarkers = (track: MapTrack): void => {
        for (const m of markers) m.remove()
        markers = []
        if (track.start) {
          const mk = new Marker({ element: makeCircleMarkerElement(START_MARKER_COLOR) })
            .setLngLat(toLngLat(track.start))
            .addTo(map)
          markers.push(mk)
        }
        if (track.finish) {
          const mk = new Marker({ element: makeCircleMarkerElement(FINISH_MARKER_COLOR) })
            .setLngLat(toLngLat(track.finish))
            .addTo(map)
          markers.push(mk)
        }
      }

      const fitToTrack = (track: MapTrack): void => {
        const b = boundsFromTrack(track)
        if (b && track.points.length > 0) {
          map.fitBounds(b, { padding: 24, maxZoom: 16 })
        } else {
          map.setCenter([0, 0])
          map.setZoom(2)
        }
      }

      const apply = (track: MapTrack): void => {
        const applyNow = (): void => {
          setTrack(track)
          updateMarkers(track)
          fitToTrack(track)
        }
        if (map.isStyleLoaded()) {
          applyNow()
        } else {
          map.once('load', applyNow)
        }
      }

      apply(options.track)

      return {
        update(next: MapRenderOptions): void {
          apply(next.track)
        },
        recenter(): void {
          fitToTrack(currentTrack)
        },
        destroy(): void {
          for (const m of markers) m.remove()
          markers = []
          removeTrackLayers()
          map.remove()
        },
      }
    },
  }
}
