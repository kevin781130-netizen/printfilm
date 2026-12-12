/** Only send workloads that the local image selector can represent. */
export function autoImageQuery(resolution: string, ratio: string, count: string, kinds: string[], loras: number) {
  if (loras || kinds.length > 1 || kinds.some(kind => kind !== 'image')) return null
  return new URLSearchParams({
    resolution, ratio: ratio === 'auto' ? '2:3' : ratio, count, reference: String(kinds.length === 1),
  })
}
