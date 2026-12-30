import type { BaseModelFamily, Lora } from '../types'
import type { P2Config, P2Overrides, P2Preset } from '../p2-api'
import { configWithOverrides } from '../p2/model'
import { matchingVoice } from './voice-selection'
import { PresetOptions } from './PresetOptions'
import './voice-selection.css'

export function SentenceVoicePicker({ index, text, config, overrides, presets, loras, activeFamily, activeVariant, disabled, onChange }: {
  index: number | null
  text: string
  config: P2Config
  overrides: P2Overrides
  presets: P2Preset[]
  loras?: Lora[]
  activeFamily?: BaseModelFamily
  activeVariant?: string
  disabled: boolean
  onChange: (presetId: string) => void
}) {
  const independent = Object.keys(overrides).length > 0
  const match = independent ? matchingVoice(configWithOverrides(config, overrides), presets) : undefined
  const selected = independent ? match?.id ?? '__custom__' : ''
  const tooltip =
    index == null
      ? '将光标放到正文中的任意一句，即可单独为该句切换常用音色。'
      : '只改第 ' +
        String(index + 1) +
        ' 句（' +
        text.slice(0, 28) +
        '）；选择“跟随整批常用音色”会恢复整批设置。'

  return (
    <div className="batch-sentence-voice" title={tooltip}>
      <label htmlFor="batch-sentence-voice-pick">
        {index == null ? '本句音色' : '第 ' + String(index + 1) + ' 句音色'}
      </label>
      <select
        id="batch-sentence-voice-pick"
        value={selected}
        disabled={disabled || index == null}
        title={tooltip}
        onChange={(event) => onChange(event.target.value)}
      >
        <option value="">
          {index == null ? '跟随整批常用音色（先定位某句）' : '跟随整批常用音色'}
        </option>
        {selected === '__custom__' ? (
          <option value="__custom__" disabled>
            本句自定义音色／参数
          </option>
        ) : null}
        <PresetOptions
          presets={presets}
          loras={loras}
          activeFamily={activeFamily}
          activeVariant={activeVariant}
          selectedPresetId={match?.id}
        />
      </select>
    </div>
  )
}
