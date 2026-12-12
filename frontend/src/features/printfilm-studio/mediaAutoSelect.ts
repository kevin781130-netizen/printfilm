export function pickAudio(ids: string[], preferred: string) {
  if (!ids.length) throw new Error('沒有可路由的語音模型')
  return ids.includes(preferred) ? preferred : ids[0]
}

export async function pickVideo(ids: string[], quote: (id: string) => Promise<number>, current: () => boolean) {
  let best = '', price = Infinity
  for (const id of new Set(ids)) {
    if (!current()) throw new Error('選模已取消')
    try {
      const cost = await quote(id)
      if (Number.isFinite(cost) && cost >= 0 && cost < price) {
        best = id
        price = cost
        if (!cost) break
      }
    } catch {
      // An incompatible mode can be rejected by the estimate endpoint.
    }
  }
  if (!best) throw new Error('目前沒有符合規格且可取得估價的影片模型')
  return best
}
