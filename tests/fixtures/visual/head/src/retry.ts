export const MAX_RETRIES = 3;
export function backoff(attempt: number): number {
  return 100 * attempt;
}
