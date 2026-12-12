/** ToolTaskQueryRequest accepts at most 50 distinct IDs per request. */
export async function pollTaskBatches<T extends { id: string }>(
  ids: string[], query: (ids: string[]) => Promise<{ data: T[] }>, active: () => boolean,
) {
  const taskIds = [...new Set(ids.filter(Boolean))]
  const hits = new Map<string, T>()
  for (let i = 0; active() && i < taskIds.length; i += 50) {
    const batch = taskIds.slice(i, i + 50)
    try {
      const result = await query(batch)
      for (const hit of result.data) if (batch.includes(hit.id)) hits.set(hit.id, hit)
    } catch {
      // Retry this batch on the next poll without starving later batches.
    }
  }
  return hits
}

export function canvasTaskStatus(hit: { status: string; generation_stage?: string }) {
  if (hit.status === 'succeeded') return 'completed'
  if (hit.status === 'cancel_requested') return 'running'
  if (hit.status === 'running' && hit.generation_stage === 'queued') return 'queued'
  return hit.status
}
