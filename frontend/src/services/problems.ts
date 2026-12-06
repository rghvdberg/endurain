import { HttpError } from '@/services/http'

/** Prefix every API problem type URN shares. */
const PROBLEM_PREFIX = 'urn:endurain:error:'

/**
 * Whether an error is an API problem of one of the given kinds. Branch on this rather than on the
 * status, because one status carries several different problems.
 *
 * @param error - The error a request rejected with.
 * @param codes - Problem codes without the URN prefix, e.g. `conflict` or `too-many-requests`.
 * @returns True for an `HttpError` whose `type` is one of the codes.
 */
export function isProblem(error: unknown, ...codes: string[]): error is HttpError {
  return (
    error instanceof HttpError &&
    error.type !== null &&
    codes.some((code) => error.type === `${PROBLEM_PREFIX}${code}`)
  )
}

/**
 * The backend's explanation of a refused request, when it gave one.
 *
 * Only a `400` carries a message meant for the caller: it says why the submitted values were
 * refused (for example which provider rejected a key). Other statuses keep the caller's own
 * generic text, so a server failure never surfaces internal details in the UI.
 *
 * @param error - The error a request rejected with.
 * @returns The detail text, or null when there is none to show.
 */
export function problemDetail(error: unknown): string | null {
  if (!(error instanceof HttpError) || error.status !== 400) {
    return null
  }
  return typeof error.detail === 'string' && error.detail.trim() !== '' ? error.detail : null
}

/**
 * Builds the "try again in N seconds" text for a throttled (429) or unavailable (503) response
 * that told the client how long to wait.
 *
 * @param error - The error a request rejected with.
 * @param t - The translate function.
 * @returns The wait text, or null when the error carries no wait so the caller keeps its own text.
 */
export function retryWaitMessage(
  error: unknown,
  t: (key: string, params: { seconds: number }) => string,
): string | null {
  if (!(error instanceof HttpError) || error.retryAfterSeconds === null) {
    return null
  }
  const seconds = error.retryAfterSeconds
  if (isProblem(error, 'too-many-requests')) {
    return t('app.retryAfter.tooManyAttempts', { seconds })
  }
  if (isProblem(error, 'service-unavailable')) {
    return t('app.retryAfter.unavailable', { seconds })
  }
  return null
}
