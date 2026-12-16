import type { BaseModelFamily, Lora } from './types'

export interface LoraRunGroup {
  runId: string
  work: string
  family: string
  name: string
  modelFamily: BaseModelFamily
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

export function runOptionLabel(run: LoraRunGroup, includeFamilyTag = false): string {
  const base = [run.name, run.runLabel].filter(Boolean).join(' · ')
  const familyTag = includeFamilyTag ? '（' + run.modelFamily + '）' : ''
  const unavailableTag = run.available ? '' : '（不可用）'
  return base + familyTag + unavailableTag
}

export function loraLabel(lora: Lora): string {
  const character = characterName(lora)
  const version = lora.run_label || lora.model_version || lora.model_family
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
): GroupedLoras {
  const runMap = new Map<string, LoraRunGroup>()
  const allRuns: LoraRunGroup[] = []

  for (const lora of loras) {
    const runId = fallbackRunId(lora)
    let group = runMap.get(runId)
    if (!group) {
      const modelFamily: BaseModelFamily = lora.model_family ?? 'v4'
      group = {
        runId,
        work: lora.work || '其他',
        family: lora.family || lora.name,
        name: characterName(lora),
        modelFamily,
        modelVersion: lora.model_version || '',
        runLabel: lora.run_label || lora.model_version || modelFamily,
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

  const compatibleRuns =
    activeFamily == null
      ? allRuns
      : allRuns.filter((run) => run.modelFamily === activeFamily)
  const incompatibleRuns =
    activeFamily == null
      ? []
      : allRuns.filter((run) => run.modelFamily !== activeFamily)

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
