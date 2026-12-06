import type { AppConfig, PublicServerSettings } from '@/features/config/types'

import { getApiBaseUrl } from '@/services/runtime'

import { DEFAULT_MAP_CONFIG } from '../defaults'

/**
 * Self-hosted defaults applied when the public server settings are
 * unreachable, so the app always boots.
 */
export const DEFAULT_APP_CONFIG: AppConfig = {
  features: {
    signUp: false,
    strava: true,
    garmin: true,
  },
  branding: {
    appName: 'Endurain',
  },
  map: DEFAULT_MAP_CONFIG,
  enabledLocales: null,
}

/**
 * Derives the app-wide runtime config from the public server settings — the
 * single source of truth for per-instance flags. Fields the public settings
 * don't yet carry (branding, integration availability, enabled
 * locales) keep their self-hosted defaults until the backend exposes them, so
 * the {@link AppConfig} abstraction stays stable when it does.
 *
 * @param settings - Public server settings from the backend.
 * @returns The resolved application configuration.
 */
export function mapServerSettingsToAppConfig(settings: PublicServerSettings): AppConfig {
  // MapTiler styles are served through this instance's proxy, which adds the server-side API
  // key. The browser never sees the key, so the public settings only name the provider.
  const styleUrl =
    settings.map_provider === 'maptiler' ? `${getApiBaseUrl()}/public/map/style.json` : undefined
  return {
    features: {
      ...DEFAULT_APP_CONFIG.features,
      signUp: settings.signup_enabled,
    },
    branding: DEFAULT_APP_CONFIG.branding,
    map: {
      tileUrl: settings.tileserver_url,
      attribution: settings.tileserver_attribution,
      styleUrl,
    },
    enabledLocales: DEFAULT_APP_CONFIG.enabledLocales,
  }
}
