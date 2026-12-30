import type { BatchPreviewController } from './useBatchPreview'
import './preview.css'

function formatPlaybackTime(seconds: number): string {
  const safe = Math.max(0, Number.isFinite(seconds) ? seconds : 0)
  if (safe > 0 && safe < 1) {
    return safe.toFixed(1) + 's'
  }
  const rounded = Math.floor(safe)
  return String(Math.floor(rounded / 60)) + ':' + String(rounded % 60).padStart(2, '0')
}

export function PreviewBar({ player }: { player: BatchPreviewController }) {
  const { state } = player
  const playing = ['playing', 'gap', 'waiting'].includes(state.phase)
  const listening = !!player.sourceBatchId && state.phase !== 'idle'
  const track = state.tracks[state.index]
  const hasDuration = Number.isFinite(state.duration) && state.duration > 0
  const maxRange = hasDuration ? state.duration : 1
  const currentPos = hasDuration ? Math.min(state.position, state.duration) : 0
  const progressPct = hasDuration ? Math.min(100, (currentPos / state.duration) * 100) : 0

  return (
    <section className="batch-preview-bar" aria-label="连续试听">
      {track && hasDuration ? (
        <div className="batch-preview-top-progress" aria-hidden="true">
          <div style={{ width: String(progressPct) + '%' }} />
        </div>
      ) : null}
      <div className="batch-preview-top">
        <div className="batch-preview-controls">
          <strong>试听</strong>
          <button
            type="button"
            className="quiet-button"
            onClick={player.playBatch}
            disabled={!player.available}
          >
            从头试听整批
          </button>
          <button
            type="button"
            className="quiet-button"
            onClick={player.previous}
            disabled={state.index <= 0}
          >
            上一句
          </button>
          <button
            type="button"
            className="quiet-button accent"
            disabled={!listening}
            onClick={playing ? player.pause : player.resume}
          >
            {playing ? '暂停' : '播放'}
          </button>
          <button
            type="button"
            className="quiet-button"
            onClick={player.next}
            disabled={!track || state.index >= state.tracks.length - 1}
          >
            下一句
          </button>
          <button
            type="button"
            className="quiet-button"
            onClick={player.stop}
            disabled={!listening}
          >
            停止
          </button>
        </div>

        <div className="batch-preview-options">
          <label className="batch-preview-auto">
            <input
              type="checkbox"
              checked={player.auto}
              onChange={(event) => player.setAuto(event.target.checked)}
            />
            <span>首句生成后自动试听</span>
          </label>
          <div className="batch-preview-gap-group">
            <label htmlFor="batch-preview-gap">句间静音（秒）</label>
            <input
              id="batch-preview-gap"
              type="number"
              min="0"
              max="30"
              step="0.1"
              value={player.gap}
              onChange={(event) =>
                player.setGap(event.target.value === '' ? 0 : Number(event.target.value))
              }
            />
          </div>
        </div>
      </div>

      {track || state.phase === 'waiting' || state.phase === 'paused' || state.message || player.syncError ? (
        <div className="batch-preview-bottom">
          <div className="batch-preview-current" role="status">
            {track ? (
              <>
                <span className="batch-preview-phase">
                  {state.phase === 'waiting'
                    ? '等待下一句生成'
                    : state.phase === 'gap'
                      ? '句间静音'
                      : state.phase === 'ended'
                        ? '试听结束'
                        : state.phase === 'paused' || state.phase === 'blocked'
                          ? '已暂停'
                          : '正在试听'}{' '}
                  · 第 {track.ordinal} 句 · {state.index + 1}/{state.tracks.length}
                </span>
                <span className="batch-preview-text" title={track.text}>
                  {track.text}
                </span>
              </>
            ) : (
              <span>
                {state.phase === 'waiting'
                  ? '等待首句生成…'
                  : '已暂停，等待生成结果。'}
              </span>
            )}
            {player.sourceBatchId && player.detached ? (
              <small className="batch-preview-detached">
                原批次 {player.sourceBatchId.slice(0, 8)} 继续试听
              </small>
            ) : null}
          </div>
          {track ? (
            <div className="batch-preview-progress">
              <span className="batch-preview-time">
                {hasDuration
                  ? formatPlaybackTime(currentPos) + ' / ' + formatPlaybackTime(state.duration)
                  : '— / —'}
              </span>
              <input
                aria-label="试听进度"
                type="range"
                min="0"
                max={maxRange}
                step="0.01"
                value={currentPos}
                disabled={
                  state.phase === 'gap' ||
                  state.phase === 'waiting' ||
                  !hasDuration
                }
                onChange={(event) => player.seek(Number(event.target.value))}
              />
            </div>
          ) : null}
          {state.message ? (
            <p className="batch-inline-warn" role="status">
              {state.message}
            </p>
          ) : null}
          {player.syncError ? (
            <p className="batch-inline-warn" role="status">
              {player.syncError}
            </p>
          ) : null}
        </div>
      ) : null}
    </section>
  )
}
