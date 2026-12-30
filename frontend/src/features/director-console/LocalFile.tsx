import { useState } from 'react'
import type { MediaKind } from '../../lib/shotMedia'
import { uploadDirectorFile } from '../../api/directorWorkflow'

export type PickDirectorFile = (file: File) => Promise<string>
export const acceptDirectorFile = (projectId: number | null, file: File) => uploadDirectorFile(projectId, file)
export default function LocalFile({ kind, label, pick, onUrl, disabled, children }: {
  kind: MediaKind; label: string; pick: PickDirectorFile; onUrl: (url: string, name: string) => void
  disabled?: boolean; children?: React.ReactNode
}) {
  const [busy, setBusy] = useState(false)
  return <label className="dc-local-file" title={label}>
    {children ?? label}
    <input type="file" accept={`${kind}/*`} aria-label={label} disabled={busy || disabled} onChange={async (event) => {
      const file = event.currentTarget.files?.[0]
      event.currentTarget.value = ''
      if (!file || (file.type && !file.type.startsWith(`${kind}/`))) return
      setBusy(true)
      try { onUrl(await pick(file), file.name) } finally { setBusy(false) }
    }} />
    {busy && <span role="status">處理中</span>}
  </label>
}
