import { useEffect, useMemo, useState } from 'react'
import type { Dispatch, SetStateAction } from 'react'
import type { Asset, BaseModelFamily, Lora } from '../types'
import type { P2Overrides, P2Preset } from '../p2-api'
import type { Batch, BatchJob, BatchSegment } from '../batch-api'
import { ConfigSummary, OverridesEditor } from '../p2/ConfigEditor'
import { formatVariantLabel } from '../lora-label'
import {
  currentJob,
  effectiveConfigFor,
  formatDuration,
  formatExpiry,
  formatFullTime,
  jobCanSelect,
  segmentStatus,
  statusLabel,
} from './model'
import { matchingVoice, voiceName } from './voice-selection'

const RESULT_PAGE_SIZE = 60
type ResultFilter = 'all' | 'pending' | 'ready' | 'failed'

interface ResultPanelProps {
  batch: Batch | null
  overrides: Record<string, P2Overrides>
  overridesDirty: Record<string, boolean>
  assets: Asset[]
  loras: Lora[]
  activeFamily?: BaseModelFamily
  activeVariant?: string
  busy: boolean
  savePaused: boolean
  onReroll: (segmentId: string) => void
  onSelect: (segmentId: string, jobId: string) => void
  onOverrideChange: (segmentId: string, overrides: P2Overrides) => void
  onLocate: (segmentId: string) => void
  onPlay: (segment: BatchSegment, job: BatchJob) => void
  onOpenOutput: (segmentId: string) => void
  presets: P2Preset[]
}

function attemptBaseModelLabel(attempt: BatchJob): string | null {
  const effective = attempt.result_metadata?.effective_config
  if (!effective || typeof effective !== 'object') return null
  const modelVariant = typeof effective.model_variant === 'string' ? effective.model_variant : null
  const modelFamily =
    effective.model_family === 'v4' || effective.model_family === 'v5'
      ? effective.model_family
      : undefined
  if (modelVariant) {
    return formatVariantLabel(modelVariant, modelFamily)
  }
  const checkpoint = typeof effective.checkpoint === 'string' ? effective.checkpoint : ''
  if (checkpoint) {
    if (/v4(?:\.\d+)?[-_ ]?large/i.test(checkpoint)) return 'v4-Large'
    if (/v4(?:\.\d+)?[-_ ]?small/i.test(checkpoint)) return 'v4-Small'
    if (/v5(?:\.\d+)?[-_ ]?large/i.test(checkpoint)) return 'v5-Large'
    if (/v5(?:\.\d+)?[-_ ]?small/i.test(checkpoint)) return 'v5-Small'
  }
  if (modelFamily) return formatVariantLabel(modelFamily, modelFamily)
  return null
}

export function ResultPanel({
  batch,
  overrides,
  overridesDirty,
  assets,
  loras,
  activeFamily = 'v4',
  activeVariant,
  busy,
  savePaused,
  onReroll,
  onSelect,
  onOverrideChange,
  onLocate,
  onPlay,
  onOpenOutput,
  presets,
}: ResultPanelProps) {
  const [expandedSettings, setExpandedSettings] = useState<Record<string, boolean>>({})
  const [expandedVersions, setExpandedVersions] = useState<Record<string, boolean>>({})
  const [filter, setFilter] = useState<ResultFilter>('all')
  const [visibleLimit, setVisibleLimit] = useState(RESULT_PAGE_SIZE)

  useEffect(() => {
    setVisibleLimit(RESULT_PAGE_SIZE)
    setFilter('all')
  }, [batch?.id])

  const counts = useMemo(() => {
    if (!batch) return { total: 0, ready: 0, pending: 0, failed: 0 }
    let ready = 0
    let pending = 0
    let failed = 0
    for (const seg of batch.segments) {
      const st = segmentStatus(seg)
      if (st === 'ready') ready += 1
      else if (st === 'failed') failed += 1
      else pending += 1
    }
    return { total: batch.segments.length, ready, pending, failed }
  }, [batch])

  const filteredEntries = useMemo(() => {
    if (!batch) return []
    const entries = batch.segments.map((segment, index) => ({
      segment,
      index,
      status: segmentStatus(segment),
    }))
    if (filter === 'all') return entries
    if (filter === 'ready') return entries.filter((e) => e.status === 'ready')
    if (filter === 'failed') {
      return entries.filter((e) => e.status === 'failed')
    }
    return entries.filter((e) => e.status !== 'ready' && e.status !== 'failed')
  }, [batch, filter])

  const visibleEntries = useMemo(
    () => filteredEntries.slice(0, visibleLimit),
    [filteredEntries, visibleLimit],
  )

  const voiceLabels = useMemo(() => {
    const map: Record<string, { label: string; title: string }> = {}
    if (!batch) return map
    for (const entry of visibleEntries) {
      const localOverrides = overrides[entry.segment.id] ?? entry.segment.overrides
      if (Object.keys(localOverrides).length === 0) continue
      const effective = effectiveConfigFor(batch.config, localOverrides)
      const preset = matchingVoice(effective, presets)
      map[entry.segment.id] = {
        label: preset ? preset.voice_name : '独立音色／参数',
        title: preset ? voiceName(preset) : '本句自定义音色／参数',
      }
    }
    return map
  }, [batch, visibleEntries, overrides, presets])

  if (!batch) {
    return (
      <section className="batch-results" aria-labelledby="batch-results-title">
        <div className="batch-section-head">
          <h2 id="batch-results-title">当前批次结果</h2>
        </div>
        <p className="batch-empty">还没有批次。在左侧输入或粘贴文本后会自动保留。</p>
      </section>
    )
  }

  function toggle(
    setter: Dispatch<SetStateAction<Record<string, boolean>>>,
    id: string,
  ): void {
    setter((value) => ({ ...value, [id]: !value[id] }))
  }

  function playCurrent(segment: BatchSegment): void {
    const job = currentJob(segment)
    if (!job || !job.audio_url) return
    onPlay(segment, job)
  }

  function playJob(segment: BatchSegment, job: BatchJob): void {
    if (!job.audio_url) return
    onPlay(segment, job)
  }

  return (
    <section className="batch-results" aria-labelledby="batch-results-title">
      <div className="batch-section-head">
        <div className="batch-results-title-group">
          <h2 id="batch-results-title">当前批次结果</h2>
          <span className="batch-results-counter">
            {counts.ready} / {counts.total} 句就绪
          </span>
        </div>
        <div className="batch-results-toolbar">
          {counts.total > 0 ? (
            <div className="batch-filter-pills" role="tablist" aria-label="按状态筛选结果">
              <button
                type="button"
                role="tab"
                aria-selected={filter === 'all'}
                className={'batch-filter-pill' + (filter === 'all' ? ' is-active' : '')}
                onClick={() => { setFilter('all'); setVisibleLimit(RESULT_PAGE_SIZE) }}
              >
                全部 {counts.total}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={filter === 'pending'}
                className={'batch-filter-pill' + (filter === 'pending' ? ' is-active' : '')}
                onClick={() => { setFilter('pending'); setVisibleLimit(RESULT_PAGE_SIZE) }}
              >
                待处理 {counts.pending}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={filter === 'ready'}
                className={'batch-filter-pill' + (filter === 'ready' ? ' is-active' : '')}
                onClick={() => { setFilter('ready'); setVisibleLimit(RESULT_PAGE_SIZE) }}
              >
                已就绪 {counts.ready}
              </button>
              {counts.failed > 0 ? (
                <button
                  type="button"
                  role="tab"
                  aria-selected={filter === 'failed'}
                  className={'batch-filter-pill is-warn' + (filter === 'failed' ? ' is-active' : '')}
                  onClick={() => { setFilter('failed'); setVisibleLimit(RESULT_PAGE_SIZE) }}
                >
                  异常 {counts.failed}
                </button>
              ) : null}
            </div>
          ) : null}
          <p className="batch-section-note">点击台词可定位并滚动右侧正文行</p>
        </div>
      </div>

      {batch.segments.length === 0 ? (
        <p className="batch-empty">右侧还没有非空台词。保存正文后，这里会按句显示状态。</p>
      ) : filteredEntries.length === 0 ? (
        <p className="batch-empty">当前筛选条件下没有台词。</p>
      ) : (
        <>
        <div className="batch-result-table" role="list">
          {visibleEntries.map(({ segment, index, status }) => {
            const job = currentJob(segment)
            const settingsOpen = expandedSettings[segment.id] === true
            const versionsOpen = expandedVersions[segment.id] === true
            const localOverrides = overrides[segment.id] ?? segment.overrides
            const effective = settingsOpen ? effectiveConfigFor(batch.config, localOverrides) : null
            const voiceBadge = voiceLabels[segment.id]
            const hasGeneratedOnce = status === 'ready' || status === 'stale' || segment.attempts.length > 0
            return (
              <article className="batch-result-block" key={segment.id} role="listitem">
                <div className="batch-result-row">
                  <span className="batch-result-index">{index + 1}</span>
                  <div className="batch-result-copy"><button
                    className="batch-result-text"
                    type="button"
                    onClick={() => onLocate(segment.id)}
                    title={segment.text}
                  >
                    {segment.text}
                  </button>
                  {voiceBadge ? <span className="batch-voice-label"
                    title={voiceBadge.title}>
                    {voiceBadge.label}
                  </span> : null}</div>
                  <span className={'batch-status ' + status}>
                    {statusLabel(status)}
                  </span>
                  {overridesDirty[segment.id] ? (
                    <span className="batch-chip warn">设置待保存</span>
                  ) : null}
                  <span className="batch-result-actions">
                    <button
                      className="quiet-button"
                      type="button"
                      disabled={!segment.output_path}
                      onClick={() => onOpenOutput(segment.id)}
                      title="打开资源管理器并选中这句当前输出的音频"
                    >
                      定位音频
                    </button>
                    <button
                      className={'quiet-button' + (job && job.audio_url && !job.purged ? ' accent' : '')}
                      type="button"
                      onClick={() => playCurrent(segment)}
                      disabled={!job || !job.audio_url || job.purged}
                    >
                      播放
                    </button>
                    <button
                      className={'quiet-button' + (hasGeneratedOnce ? '' : ' accent')}
                      type="button"
                      onClick={() => onReroll(segment.id)}
                      disabled={busy || savePaused}
                      title={hasGeneratedOnce ? '单独重新生成这一句（高优先级）' : '立即单独生成这一句'}
                    >
                      {hasGeneratedOnce ? '重抽' : '生成本句'}
                    </button>
                    <button
                      className="quiet-button"
                      type="button"
                      aria-expanded={versionsOpen}
                      onClick={() => toggle(setExpandedVersions, segment.id)}
                    >
                      版本 {segment.attempts.length}
                    </button>
                    <button
                      className="quiet-button"
                      type="button"
                      aria-expanded={settingsOpen}
                      onClick={() => toggle(setExpandedSettings, segment.id)}
                    >
                      设置
                    </button>
                  </span>
                </div>

                {segment.output_error ? (
                  <p className="batch-inline-error" role="alert">
                    输出失败：{segment.output_error}
                  </p>
                ) : null}
                {segment.selected_stale ? (
                  <p className="batch-inline-warn">
                    这一句的正文已修改，当前音频来自旧正文；重新生成成功后会替换输出。
                  </p>
                ) : null}

                {versionsOpen ? (
                  <div className="batch-versions">
                    {segment.attempts.length === 0 ? (
                      <p className="batch-empty-line">这一句还没有生成记录。</p>
                    ) : (
                      [...segment.attempts]
                        .sort((a, b) => b.created_at.localeCompare(a.created_at))
                        .map((attempt) => {
                          const selected = segment.selected_job_id === attempt.id
                          const selectable = jobCanSelect(segment, attempt)
                          const attemptModel = attemptBaseModelLabel(attempt)
                          return (
                            <div className="batch-version-row" key={attempt.id}>
                              <span className={'batch-status ' + attempt.status}>
                                {attempt.status === 'succeeded'
                                  ? selected
                                    ? attempt.stale
                                      ? '旧选中'
                                      : '当前'
                                    : '成功'
                                  : attempt.status === 'pending'
                                    ? '排队'
                                    : attempt.status === 'running'
                                      ? '生成中'
                                      : attempt.status === 'failed'
                                        ? '失败'
                                        : attempt.status === 'interrupted'
                                          ? '中断'
                                          : '取消'}
                              </span>
                              <span className="batch-version-time">
                                {formatFullTime(attempt.created_at)}
                              </span>
                              <span className="batch-version-meta">
                                {formatDuration(attempt.result_metadata?.audio_seconds)}
                                {attemptModel ? ' · ' + attemptModel : ''}
                                {attempt.result_metadata?.used_seed !== undefined
                                  ? ' · seed ' +
                                    String(attempt.result_metadata.used_seed)
                                  : ''}
                              </span>
                              {attempt.stale ? (
                                <span className="batch-chip warn">旧版本</span>
                              ) : null}
                              {attempt.purged ? (
                                <span className="batch-chip">音频已清理</span>
                              ) : (
                                <span className="batch-version-expiry">
                                  {selected
                                    ? attempt.stale
                                      ? '当前选中（旧正文）'
                                      : '当前版本'
                                    : formatExpiry(attempt.expires_at)}
                                </span>
                              )}
                              {attempt.error ? (
                                <span className="batch-inline-error">{attempt.error}</span>
                              ) : null}
                              <span className="batch-version-actions">
                                <button
                                  className="quiet-button"
                                  type="button"
                                  disabled={!attempt.audio_url || attempt.purged}
                                  onClick={() => playJob(segment, attempt)}
                                >
                                  试听
                                </button>
                                <button
                                  className="quiet-button accent"
                                  type="button"
                                  disabled={selected || !selectable || busy || savePaused}
                                  onClick={() => onSelect(segment.id, attempt.id)}
                                >
                                  {selected ? '当前版本' : '设为当前'}
                                </button>
                              </span>
                            </div>
                          )
                        })
                    )}
                    <p className="batch-hint">
                      旧版本可试听；只有与当前正文一致且未清理的成功版本能设为当前。
                    </p>
                  </div>
                ) : null}

                {settingsOpen ? (
                  <div className="batch-segment-settings">
                    <div className="batch-segment-settings-head">
                      <div>
                        <strong>这一句的设置</strong>
                        <p>未覆盖的字段继承整批配置。</p>
                      </div>
                      {segment.output_path ? (
                        <span className="batch-output-path" title={segment.output_path}>
                          当前输出：{segment.output_path}
                        </span>
                      ) : null}
                    </div>
                    <OverridesEditor
                      overrides={localOverrides}
                      inherited={batch.config}
                      onChange={(next) => onOverrideChange(segment.id, next)}
                      assets={assets}
                      loras={loras}
                      activeFamily={activeFamily}
                      activeVariant={activeVariant}
                      idPrefix={'batch-segment-' + segment.id}
                      disabled={false}
                    />
                    {effective ? (
                      <details className="batch-effective-preview">
                        <summary>有效配置预览</summary>
                        <ConfigSummary
                          config={effective}
                          assets={assets}
                          loras={loras}
                          activeFamily={activeFamily}
                        />
                      </details>
                    ) : null}
                  </div>
                ) : null}
              </article>
            )
          })}
        </div>
        {filteredEntries.length > visibleLimit ? (
          <div className="batch-results-more">
            <span>
              当前显示前 {visibleEntries.length} / {filteredEntries.length} 句
            </span>
            <button
              className="quiet-button"
              type="button"
              onClick={() => setVisibleLimit((v) => v + RESULT_PAGE_SIZE)}
            >
              再显示 {Math.min(RESULT_PAGE_SIZE, filteredEntries.length - visibleLimit)} 句
            </button>
            <button
              className="quiet-button"
              type="button"
              onClick={() => setVisibleLimit(filteredEntries.length)}
            >
              展开全部 {filteredEntries.length} 句
            </button>
          </div>
        ) : null}
        </>
      )}

      <div className="batch-results-foot">
        <span>批次短编号：{batch.id.slice(0, 8)}</span>
        <span>处理方式：{batch.processing.mode === 'article' ? '文章提取' : batch.processing.mode === 'lines' ? '一行一个音频' : '原样直通'}</span>
      </div>
    </section>
  )
}
