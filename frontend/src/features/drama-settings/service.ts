/** Local extension boundary: stored settings are data, generation is a command.
 * The port deliberately reuses the upstream drama API types and TaskRun endpoint.
 * No provider selection, fallback, registry or generation lifecycle lives here.
 */
import type { dramaApi } from '../../api/drama'

export type DramaSettingsPort = Pick<typeof dramaApi,
  'getScript' | 'getProject' | 'updateScript' | 'scriptSummary'>

export const SUMMARY_GENERATION_ERROR = '摘要生成失败，请检查模型配置。已保存的设定仍可读取和编辑。'

export function createDramaSettingsService(port: DramaSettingsPort) {
  return {
    async read(projectId: number) {
      const [script, project] = await Promise.all([
        port.getScript(projectId), port.getProject(projectId),
      ])
      return { script, project }
    },
    save(projectId: number, patch: Parameters<DramaSettingsPort['updateScript']>[1]) {
      return port.updateScript(projectId, patch)
    },
    // Only an explicit UI action may call this command; never call from read/save.
    generateSummary(projectId: number) {
      return port.scriptSummary({ project_id: projectId })
    },
  }
}
