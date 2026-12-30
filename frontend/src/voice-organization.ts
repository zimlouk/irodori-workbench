import type { Asset, BaseModelFamily, Lora } from './types'
import type { P2Preset } from './p2-api'
import {
  characterName,
  formatVariantLabel,
  isLoraCompatible,
  normalizeVariant,
} from './lora-label'

export type PresetVersionFilter = 'compatible' | 'all' | 'v5' | 'v4'

export interface PresetModelInfo {
  kind: 'base' | 'lora' | 'missing'
  family: BaseModelFamily | null
  variant: string | null
  label: string
  lora?: Lora
}

export interface PartitionedPresets {
  compatible: P2Preset[]
  incompatible: P2Preset[]
}

export interface AssetGroup {
  key: string
  label: string
  characterFamily: string | null
  characterLabel: string | null
  track: string
  recommended: boolean
  totalDurationSeconds: number
  assets: Asset[]
}

const PREFIX_TOKENS = new Set(['p1', 'p2', 'ref', 'refs', 'v3', 'v4', 'v5', 'gold', 'voice'])

const TRACK_LABELS: Record<string, string> = {
  gold: '黄金参考',
  omote_gold: 'omote（营业）',
  omote: 'omote（营业）',
  honne_gold: 'honne（本音）',
  honne: 'honne（本音）',
  p1: 'p1 参考',
  p2: 'p2 参考',
}

export function presetModelInfo(preset: P2Preset, loras: Lora[]): PresetModelInfo {
  const loraId = preset.config.lora_id
  if (!loraId) {
    return { kind: 'base', family: null, variant: null, label: '基础模型' }
  }
  const lora = loras.find((item) => item.id === loraId)
  if (!lora) {
    return { kind: 'missing', family: null, variant: null, label: '模型缺失' }
  }
  const family: BaseModelFamily = lora.model_family ?? 'v4'
  const variant = normalizeVariant(lora.model_variant) ?? family
  return {
    kind: 'lora',
    family,
    variant,
    label: formatVariantLabel(variant, family),
    lora,
  }
}

export function isPresetCompatible(
  preset: P2Preset,
  loras: Lora[],
  activeFamily?: BaseModelFamily | null,
  activeVariant?: string | null,
): boolean {
  if (!activeFamily && !normalizeVariant(activeVariant)) {
    return true
  }
  const info = presetModelInfo(preset, loras)
  if (info.kind === 'base') return true
  if (info.kind === 'missing') return false
  return isLoraCompatible(info.family, info.variant, activeFamily, activeVariant)
}

export function partitionPresets(
  presets: P2Preset[],
  loras: Lora[],
  activeFamily?: BaseModelFamily | null,
  activeVariant?: string | null,
): PartitionedPresets {
  if ((!activeFamily && !normalizeVariant(activeVariant)) || loras.length === 0) {
    return { compatible: [...presets], incompatible: [] }
  }
  const compatible: P2Preset[] = []
  const incompatible: P2Preset[] = []
  for (const preset of presets) {
    if (isPresetCompatible(preset, loras, activeFamily, activeVariant)) {
      compatible.push(preset)
    } else {
      incompatible.push(preset)
    }
  }
  return { compatible, incompatible }
}

export function filterPresets(
  presets: P2Preset[],
  loras: Lora[],
  options: {
    query?: string
    versionFilter?: PresetVersionFilter
    activeFamily?: BaseModelFamily | null
    activeVariant?: string | null
  },
): P2Preset[] {
  const query = (options.query ?? '').trim().toLowerCase()
  const versionFilter = options.versionFilter ?? 'all'

  return presets.filter((preset) => {
    const info = presetModelInfo(preset, loras)
    if (versionFilter === 'compatible') {
      if (!isPresetCompatible(preset, loras, options.activeFamily, options.activeVariant)) {
        return false
      }
    } else if (versionFilter === 'v5') {
      if (info.kind !== 'base' && info.family !== 'v5') return false
    } else if (versionFilter === 'v4') {
      if (info.kind !== 'base' && info.family !== 'v4') return false
    }

    if (!query) return true
    const haystack = [
      preset.voice_name,
      preset.name,
      preset.work ?? '',
      info.label,
      info.lora?.family ?? '',
      info.lora?.name ?? '',
      info.lora?.relative_path ?? '',
    ]
      .join(' ')
      .toLowerCase()
    return haystack.includes(query)
  })
}

function buildFamilyDirectory(loras: Lora[]): {
  byFamily: Map<string, { family: string; label: string; rank: number }>
  byCharName: Map<string, string>
} {
  const byFamily = new Map<string, { family: string; label: string; rank: number }>()
  const byCharName = new Map<string, string>()
  let rank = 0
  for (const lora of loras) {
    const rawFamily = (lora.family || '').trim()
    if (!rawFamily) continue
    const key = rawFamily.toLowerCase()
    const label = characterName(lora)
    if (!byFamily.has(key)) {
      byFamily.set(key, { family: rawFamily, label, rank: rank++ })
    }
    if (label && !byCharName.has(label.toLowerCase())) {
      byCharName.set(label.toLowerCase(), key)
    }
  }
  return { byFamily, byCharName }
}

function formatTrackLabel(track: string): string {
  const norm = track.trim().toLowerCase()
  if (!norm) return ''
  return TRACK_LABELS[norm] ?? track
}

function stripWavExt(name: string): string {
  return name.replace(/\.wav$/i, '').trim()
}

function stripTrailingIndex(stem: string): string {
  return stem.replace(/(?:[_-\s]+)?\d{1,3}$/, '').trim()
}

function normalizeFamilyToken(
  token: string,
  byFamily: Map<string, { family: string; label: string; rank: number }>,
  byCharName: Map<string, string>,
): string | null {
  const clean = token
    .replace(/[（(][^）)]*[）)]/g, '')
    .trim()
    .toLowerCase()
  if (!clean) return null
  if (byFamily.has(clean)) return clean
  if (byCharName.has(clean)) return byCharName.get(clean) ?? null
  // Handle common "-ko" suffix variants (e.g., "<name>ko" -> "<name>").
  if (clean.endsWith('ko') && clean.length > 4) {
    const stem = clean.slice(0, -2)
    if (byFamily.has(stem)) return stem
  }
  return null
}

function classifyAsset(
  asset: Asset,
  byFamily: Map<string, { family: string; label: string; rank: number }>,
  byCharName: Map<string, string>,
): {
  characterFamilyKey: string | null
  track: string
  fallbackStem: string | null
} {
  const stem = stripWavExt(asset.name)
  const hadIndex = /(?:[_-\s]+)\d{1,3}$/.test(stem)
  const base = hadIndex ? stripTrailingIndex(stem) : stem
  const tokens = base.split(/[_-\s]+/).filter(Boolean)

  if (tokens.length > 0) {
    const firstFamily = normalizeFamilyToken(tokens[0], byFamily, byCharName)
    if (firstFamily) {
      const rest = tokens.slice(1).join('_')
      return { characterFamilyKey: firstFamily, track: rest, fallbackStem: null }
    }

    if (tokens.length >= 2 && PREFIX_TOKENS.has(tokens[0].toLowerCase())) {
      const secondFamily = normalizeFamilyToken(tokens[1], byFamily, byCharName)
      if (secondFamily) {
        const rest = [tokens[0], ...tokens.slice(2)].join('_')
        return { characterFamilyKey: secondFamily, track: rest, fallbackStem: null }
      }
    }
  }

  // Also check if stem starts directly with a known character display name.
  const lowerStem = base.toLowerCase()
  for (const [charLower, famKey] of byCharName.entries()) {
    if (charLower.length >= 2 && lowerStem.startsWith(charLower)) {
      const rest = base.slice(charLower.length).replace(/^[_-\s]+/, '')
      return { characterFamilyKey: famKey, track: rest, fallbackStem: null }
    }
  }

  // Fallback grouping for multi-clip assets sharing the same numbered stem.
  if (hadIndex && base.length >= 2 && base.length <= 40) {
    return { characterFamilyKey: null, track: '', fallbackStem: base }
  }

  return { characterFamilyKey: null, track: '', fallbackStem: null }
}

export function groupAssets(
  assets: Asset[],
  loras: Lora[] = [],
  options: {
    selectedLoraId?: string | null
    query?: string
  } = {},
): AssetGroup[] {
  const { byFamily, byCharName } = buildFamilyDirectory(loras)
  const selectedLora = options.selectedLoraId
    ? loras.find((item) => item.id === options.selectedLoraId)
    : undefined
  const selectedFamilyKey = selectedLora?.family?.trim().toLowerCase() || null
  const query = (options.query ?? '').trim().toLowerCase()

  const classified = assets.map((asset) => ({
    asset,
    info: classifyAsset(asset, byFamily, byCharName),
  }))

  // Count fallback stems so only >=2 clips with the same stem form a dedicated group.
  const fallbackCounts = new Map<string, number>()
  for (const entry of classified) {
    const stem = entry.info.fallbackStem
    if (stem) {
      const key = stem.toLowerCase()
      fallbackCounts.set(key, (fallbackCounts.get(key) ?? 0) + 1)
    }
  }

  const groupMap = new Map<
    string,
    {
      key: string
      label: string
      characterFamily: string | null
      characterLabel: string | null
      track: string
      recommended: boolean
      rank: number
      assets: Asset[]
    }
  >()

  for (const { asset, info } of classified) {
    let key: string
    let label: string
    let characterFamily: string | null = null
    let characterLabel: string | null = null
    let track = info.track
    let recommended = false
    let rank = 10000

    if (info.characterFamilyKey) {
      const fam = byFamily.get(info.characterFamilyKey)!
      characterFamily = fam.family
      characterLabel = fam.label
      recommended = selectedFamilyKey !== null && info.characterFamilyKey === selectedFamilyKey
      rank = fam.rank
      const trackKey = track.toLowerCase()
      key = 'char:' + info.characterFamilyKey + '::' + trackKey
      const prettyTrack = formatTrackLabel(track)
      label = prettyTrack ? fam.label + ' · ' + prettyTrack : fam.label
    } else if (
      info.fallbackStem &&
      (fallbackCounts.get(info.fallbackStem.toLowerCase()) ?? 0) >= 2
    ) {
      key = 'stem:' + info.fallbackStem.toLowerCase()
      label = info.fallbackStem
      track = info.fallbackStem
      rank = 9000
    } else {
      key = 'other'
      label = '其他参考素材'
      track = ''
      rank = 99999
    }

    let group = groupMap.get(key)
    if (!group) {
      group = {
        key,
        label,
        characterFamily,
        characterLabel,
        track,
        recommended,
        rank,
        assets: [],
      }
      groupMap.set(key, group)
    }
    group.assets.push(asset)
  }

  const result: AssetGroup[] = []
  for (const group of groupMap.values()) {
    group.assets.sort((a, b) =>
      a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' }),
    )
    const filteredAssets = !query
      ? group.assets
      : group.assets.filter((asset) => {
          const hay = [
            asset.name,
            group.label,
            group.characterFamily ?? '',
            group.characterLabel ?? '',
            group.track,
          ]
            .join(' ')
            .toLowerCase()
          return hay.includes(query)
        })
    if (filteredAssets.length === 0) continue
    const totalDurationSeconds = filteredAssets.reduce(
      (sum, item) => sum + (Number.isFinite(item.duration_seconds) ? item.duration_seconds : 0),
      0,
    )
    result.push({
      key: group.key,
      label: group.label,
      characterFamily: group.characterFamily,
      characterLabel: group.characterLabel,
      track: group.track,
      recommended: group.recommended,
      totalDurationSeconds,
      assets: filteredAssets,
    })
  }

  result.sort((a, b) => {
    if (a.recommended !== b.recommended) return a.recommended ? -1 : 1
    const rankA = groupMap.get(a.key)?.rank ?? 99999
    const rankB = groupMap.get(b.key)?.rank ?? 99999
    if (rankA !== rankB) return rankA - rankB
    // Within the same character, put named tracks (gold/omote/honne) before bare singletons.
    const aHasTrack = a.track.length > 0 ? 0 : 1
    const bHasTrack = b.track.length > 0 ? 0 : 1
    if (aHasTrack !== bHasTrack) return aHasTrack - bHasTrack
    return a.label.localeCompare(b.label, 'zh-CN', { numeric: true })
  })

  return result
}

export function appendUniqueIds(current: string[], additions: string[]): string[] {
  const seen = new Set(current)
  const next = [...current]
  for (const id of additions) {
    if (!seen.has(id)) {
      seen.add(id)
      next.push(id)
    }
  }
  return next
}

export function sameIdSequence(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((value, index) => value === b[index])
}
