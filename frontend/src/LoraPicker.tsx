import { useMemo } from 'react'
import type { BaseModelFamily, Lora } from './types'
import {
  checkpointOptionLabel,
  formatVariantLabel,
  groupLoraRuns,
  isLoraCompatible,
  runOptionLabel,
} from './lora-label'

interface LoraPickerProps {
  id: string
  value: string | null
  loras: Lora[]
  activeFamily?: BaseModelFamily
  activeVariant?: string
  disabled?: boolean
  emptyOptionLabel?: string
  unknownOptionLabel?: (id: string) => string
  runAriaLabel?: string
  checkpointAriaLabel?: string
  onChange: (loraId: string | null) => void
}

export function LoraPicker({
  id,
  value,
  loras,
  activeFamily,
  activeVariant,
  disabled = false,
  emptyOptionLabel = '基础模型（不加载 LoRA）',
  unknownOptionLabel = (missingId) => '未知 LoRA（' + missingId + '）',
  runAriaLabel,
  checkpointAriaLabel = '选择 Checkpoint',
  onChange,
}: LoraPickerProps) {
  const grouped = useMemo(
    () => groupLoraRuns(loras, value, activeFamily, activeVariant),
    [loras, value, activeFamily, activeVariant],
  )

  const {
    allRuns,
    compatibleWorks,
    incompatibleRuns,
    useWorkOptgroups,
    selectedLora,
    selectedRun,
  } = grouped

  const unknownValue = value && !selectedLora ? '__unknown__:' + value : null
  const runSelectValue = selectedRun ? selectedRun.runId : (unknownValue ?? '')
  const runIncompatible = Boolean(
    (activeFamily || activeVariant) &&
      selectedRun &&
      !isLoraCompatible(selectedRun.modelFamily, selectedRun.modelVariant, activeFamily, activeVariant),
  )
  const activeLabel = formatVariantLabel(activeVariant, activeFamily)

  function handleRunChange(nextRunValue: string): void {
    if (!nextRunValue) {
      onChange(null)
      return
    }
    if (nextRunValue.startsWith('__unknown__:')) {
      return
    }
    const target = allRuns.find((run) => run.runId === nextRunValue)
    if (!target) return
    onChange(target.defaultLora.id)
  }

  return (
    <div className={'lora-picker' + (selectedRun ? '' : ' is-single')}>
      <select
        id={id}
        className="lora-picker-run"
        aria-label={runAriaLabel}
        value={runSelectValue}
        disabled={disabled}
        onChange={(event) => handleRunChange(event.target.value)}
      >
        <option value="">{emptyOptionLabel}</option>
        {unknownValue && value ? (
          <option value={unknownValue}>{unknownOptionLabel(value)}</option>
        ) : null}
        {useWorkOptgroups
          ? compatibleWorks.map((workGroup) => (
              <optgroup key={workGroup.work} label={workGroup.work}>
                {workGroup.runs.map((run) => (
                  <option
                    key={run.runId}
                    value={run.runId}
                    disabled={!run.available}
                  >
                    {runOptionLabel(run)}
                  </option>
                ))}
              </optgroup>
            ))
          : compatibleWorks.flatMap((workGroup) =>
              workGroup.runs.map((run) => (
                <option
                  key={run.runId}
                  value={run.runId}
                  disabled={!run.available}
                >
                  {runOptionLabel(run)}
                </option>
              )),
            )}
        {incompatibleRuns.length > 0 && (activeFamily || activeVariant) ? (
          <optgroup
            label={'其他底模版本 LoRA（与当前 ' + activeLabel + ' 不兼容）'}
          >
            {incompatibleRuns.map((run) => (
              <option
                key={run.runId}
                value={run.runId}
                disabled={run.runId !== selectedRun?.runId}
              >
                {runOptionLabel(run, true)}
              </option>
            ))}
          </optgroup>
        ) : null}
      </select>

      {selectedRun ? (
        <select
          id={id + '-checkpoint'}
          className="lora-picker-checkpoint"
          aria-label={checkpointAriaLabel}
          value={selectedLora?.id ?? selectedRun.defaultLora.id}
          disabled={disabled || runIncompatible}
          onChange={(event) => onChange(event.target.value || null)}
        >
          {selectedRun.checkpoints.map((cp) => (
            <option
              key={cp.id}
              value={cp.id}
              disabled={!cp.available && cp.id !== value}
              title={cp.relative_path ?? cp.checkpoint}
            >
              {checkpointOptionLabel(cp)}
            </option>
          ))}
        </select>
      ) : null}
    </div>
  )
}
