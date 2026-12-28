import type { ModelChange, ModelCheckResult, ModelSource } from './api'

export const sourceNames: Record<string, string> = {
  custom: '监测 Key',
  gateway: '自动请求 Key',
  newapi: '公开目录',
  newapi_user: '账号可见模型',
  sub2api: '账号可见渠道',
  model_plaza: '模型广场',
  public: '公开模型接口',
  channel_monitor: '站点监测样本',
  unknown: '自动识别',
}

export function searchCatalog(sources: ModelSource[], input: string) {
  const query = input.trim().toLowerCase()
  return sources.flatMap((source) => {
    const siteMatch = !query || [source.base_url, source.account_name].some((s) => s?.toLowerCase().includes(query))
    const matches = siteMatch ? source.models : source.models.filter((name) => name.toLowerCase().includes(query))
    return siteMatch || matches.length ? [{ source, matches, expand: !siteMatch }] : []
  })
}

export function searchChanges(items: ModelChange[], input: string) {
  const query = input.trim().toLowerCase()
  return items.filter((item) => [item.base_url, ...item.added, ...item.removed].some((s) => s.toLowerCase().includes(query)))
}

export function checkSummary(result: ModelCheckResult) {
  const details = [`检查 ${result.checked} 个站点`, `${result.new} 条变更`]
  if (result.needs_key) details.push(`${result.needs_key} 个需配置 Key`)
  if (result.failed) details.push(`${result.failed} 个失败`)
  if (result.unsupported) details.push(`${result.unsupported} 个暂不支持`)
  return details.join('，')
}

export function newChanges(items: ModelChange[], previousId: number | null) {
  if (previousId === null) return []
  return items.filter((item) => !item.is_read && item.id > previousId)
}
