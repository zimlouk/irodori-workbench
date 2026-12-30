import { useMemo, useState } from 'react'
import type { Asset, BaseModelFamily, Lora } from '../types'
import type {
  P2Config,
  P2Preset,
  P2PresetInput,
  P2PresetUpdate,
} from '../p2-api'
import { ConfigEditor } from '../p2/ConfigEditor'
import { AssetPanel, PresetPanel } from '../p2/Panels'
import { cloneConfig } from './model'
import { matchingVoice, voiceName } from './voice-selection'
import { PresetOptions } from './PresetOptions'
import { PresetOrderPanel } from './PresetOrderPanel'
import { LoraPicker } from '../LoraPicker'
import { formatVariantLabel, isLoraCompatible } from '../lora-label'
import './voice-settings.css'

type LibraryTab = 'presets' | 'order' | 'assets'

interface SettingsPanelProps {
  config: P2Config
  outputDir: string
  assets: Asset[]
  loras: Lora[]
  activeFamily?: BaseModelFamily
  activeVariant?: string
  activeBaseName?: string
  presets: P2Preset[]
  presetsLoading: boolean
  presetsError: string | null
  assetsLoading: boolean
  assetsError: string | null
  busy: boolean
  hasBatch: boolean
  onConfigChange: (config: P2Config) => void
  onOutputDirChange: (value: string) => void
  onOpenOutput: () => void
  onRefreshPresets: () => void
  onCreatePreset: (input: P2PresetInput) => Promise<P2Preset | null>
  onUpdatePreset: (
    id: string,
    input: P2PresetUpdate,
  ) => Promise<P2Preset | null>
  onDeletePreset?: (id: string, version: number) => Promise<boolean>
  onPresetOrderSaved: (presets:P2Preset[]) => void
  onRefreshAssets: () => void
  onRefreshLoras?: () => void
  onAssetUploaded: (asset: Asset) => void
  onRenameAsset: (id: string, name: string) => Promise<boolean>
}

export function SettingsPanel({
  config,
  outputDir,
  assets,
  loras,
  activeFamily = 'v4',
  activeVariant,
  activeBaseName,
  presets,
  presetsLoading,
  presetsError,
  assetsLoading,
  assetsError,
  busy,
  hasBatch,
  onConfigChange,
  onOutputDirChange,
  onOpenOutput,
  onRefreshPresets,
  onCreatePreset,
  onUpdatePreset,
  onDeletePreset,
  onPresetOrderSaved,
  onRefreshAssets,
  onRefreshLoras,
  onAssetUploaded,
  onRenameAsset,
}: SettingsPanelProps) {
  const [presetQuery, setPresetQuery] = useState('')
  const [paramsOpen, setParamsOpen] = useState(false)
  const [libraryOpen, setLibraryOpen] = useState(false)
  const [libraryTab, setLibraryTab] = useState<LibraryTab>('presets')

  const referenceLabel =
    config.reference_asset_ids.length === 0
      ? '无参考'
      : String(config.reference_asset_ids.length) + ' 个参考'
  const selectedVoice = matchingVoice(config, presets)
  const selectedLora = loras.find((item) => item.id === config.lora_id)
  const resolvedVariant = activeVariant ?? activeFamily
  const activeVariantLabel = formatVariantLabel(resolvedVariant, activeFamily)
  const baseLabel = activeBaseName || activeVariantLabel
  const compatibleLoras = loras.filter((item) =>
    isLoraCompatible(item.model_family ?? 'v4', item.model_variant, activeFamily, resolvedVariant),
  )
  const loraIncompatible = Boolean(
    selectedLora &&
      !isLoraCompatible(
        selectedLora.model_family ?? 'v4',
        selectedLora.model_variant,
        activeFamily,
        resolvedVariant,
      ),
  )
  const selectedLoraVariantLabel = selectedLora
    ? formatVariantLabel(selectedLora.model_variant, selectedLora.model_family ?? 'v4')
    : ''
  const v5VoiceRefConflict =
    activeFamily === 'v5' &&
    config.reference_asset_ids.length > 0 &&
    (config.voice_caption ?? '').trim().length > 0

  const filteredPresets = useMemo(() => {
    const q = presetQuery.trim().toLowerCase()
    if (!q) return presets
    return presets.filter((item) => {
      if (selectedVoice && item.id === selectedVoice.id) return true
      const hay = [item.voice_name, item.name, item.work ?? ''].join(' ').toLowerCase()
      return hay.includes(q)
    })
  }, [presets, presetQuery, selectedVoice])

  const captionSummary =
    activeFamily === 'v5'
      ? (config.style_caption?.trim() || config.voice_caption?.trim()
          ? 'Style / Voice Caption 已填写'
          : '未填写 Style / Voice Caption')
      : config.caption.trim()
        ? 'Caption：' + config.caption.trim().slice(0, 32)
        : '未填写 Caption'

  const effectiveParamsOpen = paramsOpen || v5VoiceRefConflict

  function loadPreset(id: string): void {
    const preset = presets.find((item) => item.id === id)
    if (!preset) return
    onConfigChange(cloneConfig(preset.config))
  }

  return (
    <section className="batch-settings batch-settings-compact" aria-labelledby="batch-settings-title">
      <div className="batch-settings-bar-top">
        <div className="batch-settings-bar-heading">
          <h2 id="batch-settings-title">声音与参数</h2>
          <span className="batch-settings-inline-summary">
            {referenceLabel} · {captionSummary}
          </span>
        </div>
        <div className="batch-settings-bar-toggles">
          <button
            className={'quiet-button' + (effectiveParamsOpen ? ' accent' : '')}
            type="button"
            aria-expanded={effectiveParamsOpen}
            onClick={() => {
              const next = !paramsOpen
              setParamsOpen(next)
              if (next) setLibraryOpen(false)
            }}
          >
            {effectiveParamsOpen ? '收起参数' : 'Caption · 参数 · 输出目录'}
          </button>
          <button
            className={'quiet-button' + (libraryOpen ? ' accent' : '')}
            type="button"
            aria-expanded={libraryOpen}
            onClick={() => {
              const next = !libraryOpen
              setLibraryOpen(next)
              if (next) setParamsOpen(false)
            }}
          >
            {libraryOpen ? '收起素材库' : '管理音色与素材'}
          </button>
          {!effectiveParamsOpen ? (
            <button
              className="quiet-button"
              type="button"
              onClick={onOpenOutput}
              disabled={busy || !hasBatch}
              title={outputDir ? '打开输出目录：' + outputDir : '打开输出目录'}
            >
              打开文件夹
            </button>
          ) : null}
        </div>
      </div>

      <div className="batch-settings-grid voice-settings-grid">
        <div
          className="batch-field voice-settings-voice"
          title={
            selectedVoice
              ? '已匹配：' + voiceName(selectedVoice) + '（载入仅复制配置，不改写预设）'
              : '载入预设会复制模型、参考、Caption 和参数。'
          }
        >
          <div className="voice-settings-model-head">
            <label htmlFor="batch-preset-select">
              常用音色{presets.length > 0 ? '（' + String(presets.length) + '）' : ''}
            </label>
            {presets.length > 6 ? (
              <input
                type="search"
                className="voice-preset-filter"
                value={presetQuery}
                onChange={(event) => setPresetQuery(event.target.value)}
                placeholder="筛选角色 / 作品…"
                aria-label="筛选常用音色"
              />
            ) : null}
          </div>
          <select
            id="batch-preset-select"
            value={selectedVoice?.id ?? '__custom__'}
            onChange={(event) => loadPreset(event.target.value)}
            disabled={busy || presets.length === 0}
            aria-label="选择常用音色并载入配置"
          >
            <option value="">
              {presets.length === 0
                ? '暂无常用音色'
                : presetQuery.trim() && filteredPresets.length === 0
                  ? '没有匹配的常用音色'
                  : '选择常用音色以载入配置'}
            </option>
            {!selectedVoice ? (
              <option value="__custom__" disabled>
                当前自定义配置（可载入常用音色）
              </option>
            ) : null}
            <PresetOptions
              presets={filteredPresets}
              loras={loras}
              activeFamily={activeFamily}
              activeVariant={resolvedVariant}
              selectedPresetId={selectedVoice?.id}
            />
          </select>
        </div>

        <div
          className="batch-field voice-settings-model"
          title={
            selectedLora?.relative_path ??
            (config.lora_id
              ? '当前模型不在可用目录中'
              : compatibleLoras.length === 0
                ? '当前无 ' + activeVariantLabel + ' LoRA，直接使用 ' + baseLabel + ' 基础模型'
                : '使用 ' + baseLabel + ' 基础模型')
          }
        >
          <div className="voice-settings-model-head">
            <label htmlFor="batch-current-lora">
              当前 LoRA / 训练版本（{activeVariantLabel}）
            </label>
            {onRefreshLoras ? (
              <button
                className="quiet-button voice-settings-refresh"
                type="button"
                disabled={busy}
                onClick={onRefreshLoras}
                title="重新扫描 lora_output 目录下的 LoRA 与 checkpoint"
              >
                刷新模型
              </button>
            ) : null}
          </div>
          <LoraPicker
            id="batch-current-lora"
            value={config.lora_id}
            loras={loras}
            activeFamily={activeFamily}
            activeVariant={resolvedVariant}
            disabled={busy}
            unknownOptionLabel={() => '未找到当前 LoRA'}
            onChange={(loraId) => onConfigChange({ ...config, lora_id: loraId })}
          />
          {loraIncompatible ? (
            <div className="batch-inline-conflict" role="alert">
              <span>
                所选 LoRA 属于 {selectedLoraVariantLabel}，与当前 {baseLabel}（{activeVariantLabel}）底模不兼容。
              </span>
              <button
                className="quiet-button"
                type="button"
                disabled={busy}
                onClick={() => onConfigChange({ ...config, lora_id: null })}
              >
                切回基础模型
              </button>
            </div>
          ) : null}
        </div>
      </div>

      {effectiveParamsOpen ? (
        <div className="batch-settings-drawer-panel">
          {activeFamily !== 'v5' ? (
            <div className="batch-caption-card">
              <div className="batch-caption-heading">
                <label htmlFor="batch-caption">整批 Caption</label>
                <span>未单独覆盖的句子使用此处 · 参考音频：{referenceLabel}</span>
              </div>
              <textarea
                id="batch-caption"
                rows={2}
                value={config.caption}
                onChange={(event) => onConfigChange({ ...config, caption: event.target.value })}
                placeholder="描述声音、情绪或语气；可选，留空清除"
              />
              <p className="batch-caption-help">
                载入常用音色会填入其 Caption；修改此处只影响当前整批，不会改写预设。
              </p>
            </div>
          ) : (
            <div className="batch-caption-card batch-v5-captions">
              <div className="batch-v5-caption-grid">
                <div className="batch-v5-caption-field">
                  <div className="batch-caption-heading">
                    <label htmlFor="batch-style-caption">整批 Style Caption（语气／风格）</label>
                    <span>可与参考音频或 Voice Caption 共用</span>
                  </div>
                  <textarea
                    id="batch-style-caption"
                    rows={2}
                    value={config.style_caption ?? ''}
                    onChange={(event) =>
                      onConfigChange({ ...config, style_caption: event.target.value })
                    }
                    placeholder="描述整句情绪、语速和演绎方式（如：落ち着いた丁寧な口調 / gentle, breathy）"
                  />
                </div>
                <div
                  className={
                    'batch-v5-caption-field' +
                    (config.reference_asset_ids.length > 0 ? ' is-muted' : '')
                  }
                >
                  <div className="batch-caption-heading">
                    <label htmlFor="batch-voice-caption">整批 Voice Caption（音色设计）</label>
                    <span>
                      当前参考音频：{referenceLabel}（与参考音频互斥）
                      {config.reference_asset_ids.length > 0 ? (
                        <>
                          {' · '}
                          <button
                            type="button"
                            className="batch-inline-link"
                            disabled={busy}
                            onClick={() => onConfigChange({ ...config, reference_asset_ids: [] })}
                          >
                            清空参考以启用
                          </button>
                        </>
                      ) : null}
                    </span>
                  </div>
                  <textarea
                    id="batch-voice-caption"
                    rows={2}
                    value={config.voice_caption ?? ''}
                    onChange={(event) =>
                      onConfigChange({ ...config, voice_caption: event.target.value })
                    }
                    placeholder="用日语或英语描述说话人声线（需清空参考音频后生效）"
                  />
                </div>
              </div>
              {v5VoiceRefConflict ? (
                <div className="batch-inline-conflict" role="alert">
                  <span>
                    v5 模式下 Voice Caption 与参考音频（当前 {referenceLabel}）不能同时使用，请清空其中一项。
                  </span>
                  <div className="batch-inline-conflict-actions">
                    <button
                      className="quiet-button"
                      type="button"
                      disabled={busy}
                      onClick={() => onConfigChange({ ...config, reference_asset_ids: [] })}
                    >
                      清空参考音频
                    </button>
                    <button
                      className="quiet-button"
                      type="button"
                      disabled={busy}
                      onClick={() => onConfigChange({ ...config, voice_caption: '' })}
                    >
                      清空 Voice Caption
                    </button>
                  </div>
                </div>
              ) : null}
              <p className="batch-caption-help batch-v5-tag-hint">
                v5 内联标签：<code>&lt;whisper&gt;…&lt;/whisper&gt;</code>、<code>&lt;emphasis&gt;</code>、<code>&lt;soft&gt;</code>、<code>&lt;fast&gt;</code>、<code>&lt;slow&gt;</code>、<code>&lt;stress&gt;</code>、<code>&lt;forceful&gt;</code>，或自由描述如 <code>[soft breathy giggle]</code>。
              </p>
            </div>
          )}

          <div className="batch-output-row">
            <label className="batch-field">
              <span>输出目录</span>
              <input
                type="text"
                value={outputDir}
                onChange={(event) => onOutputDirChange(event.target.value)}
                placeholder="例如 D:\voice-output"
                spellCheck={false}
              />
            </label>
            <button
              className="quiet-button"
              type="button"
              onClick={onOpenOutput}
              disabled={busy || !hasBatch}
            >
              打开文件夹
            </button>
          </div>
          <p className="batch-hint">
            所有批次写入同一目录；每句只保留当前选中版本的输出文件。新一批会继承整批配置与临时替换。
          </p>

          <details className="batch-settings-details">
            <summary>展开高级生成参数与参考音频顺序</summary>
            <ConfigEditor
              value={config}
              onChange={onConfigChange}
              assets={assets}
              loras={loras}
              activeFamily={activeFamily}
              activeVariant={resolvedVariant}
              idPrefix="batch-global"
              disabled={false}
              showCaption={false}
              showLora={false}
            />
          </details>
        </div>
      ) : null}

      {libraryOpen ? (
        <div className="batch-settings-drawer-panel batch-library-panel">
          <div className="batch-library-tabs" role="tablist" aria-label="音色与素材管理">
            <button
              type="button"
              role="tab"
              aria-selected={libraryTab === 'presets'}
              className={'batch-filter-pill' + (libraryTab === 'presets' ? ' is-active' : '')}
              onClick={() => setLibraryTab('presets')}
            >
              常用音色管理（{presets.length}）
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={libraryTab === 'order'}
              className={'batch-filter-pill' + (libraryTab === 'order' ? ' is-active' : '')}
              onClick={() => setLibraryTab('order')}
            >
              调整预设顺序
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={libraryTab === 'assets'}
              className={'batch-filter-pill' + (libraryTab === 'assets' ? ' is-active' : '')}
              onClick={() => setLibraryTab('assets')}
            >
              参考素材管理（{assets.length}）
            </button>
          </div>

          <div className="batch-library-body">
            {libraryTab === 'presets' ? (
              <PresetPanel
                presets={presets}
                assets={assets}
                loras={loras}
                activeFamily={activeFamily}
                activeVariant={resolvedVariant}
                loading={presetsLoading}
                error={presetsError}
                busy={busy}
                onRefresh={onRefreshPresets}
                onCreate={onCreatePreset}
                onUpdate={onUpdatePreset}
                onDelete={onDeletePreset}
              />
            ) : libraryTab === 'order' ? (
              <PresetOrderPanel
                presets={presets}
                onSaved={onPresetOrderSaved}
                embedded
              />
            ) : (
              <AssetPanel
                assets={assets}
                loras={loras}
                loading={assetsLoading}
                error={assetsError}
                onRefresh={onRefreshAssets}
                onUploaded={onAssetUploaded}
                onRename={onRenameAsset}
              />
            )}
          </div>
        </div>
      ) : null}
    </section>
  )
}
