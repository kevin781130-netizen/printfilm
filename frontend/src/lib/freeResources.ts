// W-fusion: free commercial-use resource rows for the code-video workbench (TVCN free-video-resources registry).
export type FreeResourceRow = {
  id: string
  title: string
  category: string
  licenseLevel: string
  licenseName: string
  sourceUrl: string
  attribution: string
}

type RegistryLike =
  | { sources?: Array<Record<string, unknown>>; attributionTemplates?: Array<Record<string, unknown>> }
  | null
  | undefined

const LEVEL_RANK: Record<string, number> = { A: 0, B: 1, C: 2, D: 3 }

export function resourceRows(registry: RegistryLike): FreeResourceRow[] {
  const sources = registry?.sources ?? []
  return sources
    .filter((s) => s.licenseLevel === 'A' || s.licenseLevel === 'B')
    .map((s) => ({
      id: String(s.id ?? ''),
      title: String(s.title ?? ''),
      category: String(s.category ?? ''),
      licenseLevel: String(s.licenseLevel ?? ''),
      licenseName: String(s.licenseName ?? ''),
      sourceUrl: String(s.sourceUrl ?? ''),
      attribution: String(s.attribution ?? ''),
    }))
    .sort(
      (a, b) =>
        (LEVEL_RANK[a.licenseLevel] ?? 9) - (LEVEL_RANK[b.licenseLevel] ?? 9) ||
        a.id.localeCompare(b.id),
    )
}

export function attributionLines(registry: RegistryLike): string[] {
  return (registry?.attributionTemplates ?? []).map((t) => String(t.license ?? '') + ': ' + String(t.template ?? ''))
}
