import type { BaseModelFamily, Lora } from './types'

export interface LoraRunGroup {
  runId: string
  work: string
  family: string
  name: string
  modelFamily: BaseModelFamily
  modelVariant: string
  modelVersion: string
  runLabel: string
  available: boolean
  defaultLora: Lora
  checkpoints: Lora[]
}

export interface LoraWorkGroup {
  work: string
  runs: LoraRunGroup[]
}

export interface GroupedLoras {
  allRuns: LoraRunGroup[]
  compatibleWorks: LoraWorkGroup[]
  incompatibleRuns: LoraRunGroup[]
  useWorkOptgroups: boolean
  selectedLora?: Lora
  selectedRun?: LoraRunGroup
}

export function characterName(lora: Lora): string {
  return lora.name.replace(/(?:_\d+|（\d+）)$/, '')
}

export function checkpointShortLabel(checkpoint?: string): string {
  if (!checkpoint) return ''
  const lower = checkpoint.toLowerCase()
  if (lower === 'checkpoint_final') return 'final'
  const best = /^checkpoint_best_val_loss_(\d+)_(\d+(?:\.\d+)?)$/i.exec(checkpoint)
  if (best) {
    const step = String(Number(best[1]))
    const lossNum = Number(best[2])
    const loss = Number.isFinite(lossNum) ? lossNum.toFixed(4) : best[2]
    return 'best · step ' + step + ' · loss ' + loss
  }
  const stepOnly = /^checkpoint_(\d+)$/i.exec(checkpoint)
  if (stepOnly) {
    return 'step ' + String(Number(stepOnly[1]))
  }
  return checkpoint
}

export function checkpointOptionLabel(lora: Lora): string {
  const base = checkpointShortLabel(lora.checkpoint || lora.relative_path || lora.id)
  const defaultTag = lora.is_default ? '（推荐）' : ''
  const unavailableTag = lora.available ? '' : '（不可用）'
  return base + defaultTag + unavailableTag
}

export function normalizeVariant(value?: string | null): string | null {
  if (!value) return null
  const text = value.trim().toLowerCase().replace(/_/g, '-')
  return text || null
}

export function formatVariantLabel(
  variant?: string | null,
  fallbackFamily?: BaseModelFamily,
): string {
  const norm = normalizeVariant(variant) ?? fallbackFamily ?? 'v4'
  switch (norm) {
    case 'v4-small':
      return 'v4-Small'
    case 'v4-large':
      return 'v4-Large'
    case 'v5-small':
      return 'v5-Small'
    case 'v5-large':
      return 'v5-Large'
    case 'v4':
      return 'v4'
    case 'v5':
      return 'v5'
    default:
      return norm
  }
}

export function isLoraCompatible(
  loraFamily?: BaseModelFamily | null,
  loraVariant?: string | null,
  activeFamily?: BaseModelFamily | null,
  activeVariant?: string | null,
): boolean {
  let lf = loraFamily ?? null
  let bf = activeFamily ?? null
  let lv = normalizeVariant(loraVariant)
  let bv = normalizeVariant(activeVariant)
  if (!lf && lv) {
    lf = lv.startsWith('v5') ? 'v5' : lv.startsWith('v4') ? 'v4' : null
  }
  if (!bf && bv) {
    bf = bv.startsWith('v5') ? 'v5' : bv.startsWith('v4') ? 'v4' : null
  }
  if (lf && bf && lf !== bf) {
    return false
  }
  lv = lv ?? lf
  bv = bv ?? bf
  if (!lv || !bv) {
    return true
  }
  if (lv === bv) {
    return true
  }
  if (bv === 'v4' || bv === 'v5') {
    return true
  }
  if ((lv === 'v4' || lv === 'v5') && bv === lv + '-small') {
    return true
  }
  return false
}

export function runOptionLabel(run: LoraRunGroup, includeFamilyTag = false): string {
  const base = [run.name, run.runLabel].filter(Boolean).join(' · ')
  const familyTag = includeFamilyTag
    ? '（' + formatVariantLabel(run.modelVariant, run.modelFamily) + '）'
    : ''
  const unavailableTag = run.available ? '' : '（不可用）'
  return base + familyTag + unavailableTag
}

export function loraLabel(lora: Lora): string {
  const character = characterName(lora)
  const version =
    lora.run_label ||
    lora.model_version ||
    formatVariantLabel(lora.model_variant, lora.model_family)
  const checkpoint = lora.checkpoint ? checkpointShortLabel(lora.checkpoint) : undefined
  return [character, version, checkpoint].filter(Boolean).join(' · ')
}

function fallbackRunId(lora: Lora): string {
  if (lora.run_id) return lora.run_id
  if (lora.relative_path) {
    const normalized = lora.relative_path.replace(/\\/g, '/')
    const lastSlash = normalized.lastIndexOf('/')
    if (lastSlash > 0) return normalized.slice(0, lastSlash)
  }
  return lora.id
}

export function groupLoraRuns(
  loras: Lora[],
  selectedLoraId?: string | null,
  activeFamily?: BaseModelFamily,
  activeVariant?: string,
): GroupedLoras {
  const runMap = new Map<string, LoraRunGroup>()
  const allRuns: LoraRunGroup[] = []

  for (const lora of loras) {
    const runId = fallbackRunId(lora)
    let group = runMap.get(runId)
    if (!group) {
      const modelFamily: BaseModelFamily = lora.model_family ?? 'v4'
      const modelVariant = normalizeVariant(lora.model_variant) ?? modelFamily
      group = {
        runId,
        work: lora.work || '其他',
        family: lora.family || lora.name,
        name: characterName(lora),
        modelFamily,
        modelVariant,
        modelVersion: lora.model_version || '',
        runLabel: lora.run_label || lora.model_version || formatVariantLabel(modelVariant, modelFamily),
        available: lora.available,
        defaultLora: lora,
        checkpoints: [],
      }
      runMap.set(runId, group)
      allRuns.push(group)
    }
    group.checkpoints.push(lora)
    if (lora.available) {
      group.available = true
    }
  }

  for (const group of allRuns) {
    group.defaultLora =
      group.checkpoints.find((cp) => cp.is_default && cp.available) ??
      group.checkpoints.find((cp) => cp.available) ??
      group.checkpoints[0]
  }

  const filterActive = activeFamily != null || Boolean(normalizeVariant(activeVariant))
  const compatibleRuns = !filterActive
    ? allRuns
    : allRuns.filter((run) =>
        isLoraCompatible(run.modelFamily, run.modelVariant, activeFamily, activeVariant),
      )
  const incompatibleRuns = !filterActive
    ? []
    : allRuns.filter(
        (run) => !isLoraCompatible(run.modelFamily, run.modelVariant, activeFamily, activeVariant),
      )

  const workMap = new Map<string, LoraWorkGroup>()
  const compatibleWorks: LoraWorkGroup[] = []
  for (const run of compatibleRuns) {
    let group = workMap.get(run.work)
    if (!group) {
      group = { work: run.work, runs: [] }
      workMap.set(run.work, group)
      compatibleWorks.push(group)
    }
    group.runs.push(run)
  }

  const useWorkOptgroups =
    compatibleWorks.length > 1 ||
    (compatibleWorks.length === 1 && compatibleWorks[0].work !== '其他')

  const selectedLora = selectedLoraId
    ? loras.find((item) => item.id === selectedLoraId)
    : undefined
  const selectedRun = selectedLora ? runMap.get(fallbackRunId(selectedLora)) : undefined

  return {
    allRuns,
    compatibleWorks,
    incompatibleRuns,
    useWorkOptgroups,
    selectedLora,
    selectedRun,
  }
}
