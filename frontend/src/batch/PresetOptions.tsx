import type { BaseModelFamily, Lora } from '../types'
import type { P2Preset } from '../p2-api'
import { formatVariantLabel } from '../lora-label'
import { partitionPresets, presetModelInfo } from '../voice-organization'
import { voiceName } from './voice-selection'

function groupByWork(presets: P2Preset[]): { work: string; items: P2Preset[] }[] {
  const groups: { work: string; items: P2Preset[] }[] = []
  for (const preset of presets) {
    const work = preset.work ?? '其他'
    const last = groups.at(-1)
    if (last?.work === work) last.items.push(preset)
    else groups.push({ work, items: [preset] })
  }
  return groups
}

export function PresetOptions({
  presets,
  loras,
  activeFamily,
  activeVariant,
  selectedPresetId,
}: {
  presets: P2Preset[]
  loras?: Lora[]
  activeFamily?: BaseModelFamily
  activeVariant?: string
  selectedPresetId?: string
}) {
  const hasFilter = Boolean(loras && loras.length > 0 && (activeFamily || activeVariant))
  const { compatible, incompatible } = hasFilter
    ? partitionPresets(presets, loras ?? [], activeFamily, activeVariant)
    : { compatible: presets, incompatible: [] }

  const compatibleGroups = groupByWork(compatible)
  const activeLabel = formatVariantLabel(activeVariant, activeFamily)

  return (
    <>
      {compatibleGroups.map((group, index) => (
        <optgroup key={group.work + ':' + String(index)} label={group.work}>
          {group.items.map((preset) => (
            <option key={preset.id} value={preset.id}>
              {voiceName(preset)}
            </option>
          ))}
        </optgroup>
      ))}
      {incompatible.length > 0 ? (
        <optgroup label={'其他底模预设（与当前 ' + activeLabel + ' 不兼容）'}>
          {incompatible.map((preset) => {
            const info = presetModelInfo(preset, loras ?? [])
            return (
              <option
                key={preset.id}
                value={preset.id}
                disabled={preset.id !== selectedPresetId}
              >
                {voiceName(preset)} [{info.label}]
              </option>
            )
          })}
        </optgroup>
      ) : null}
    </>
  )
}
