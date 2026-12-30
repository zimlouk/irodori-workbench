import type {
  Asset,
  BaseModelFamily,
  BaseModelItem,
  BaseModelsState,
  CreateJobInput,
  InferenceCapabilities,
  Job,
  JobMode,
  JobReferenceSummary,
  JobResultMetadata,
  JobStatus,
  Lora,
  RuntimeSettingsState,
  ServiceStatus,
} from './types'

const API_ROOT = '/api/v1'

export const MAX_ASSET_BYTES = 30 * 1024 * 1024
export const MAX_TEXT_LENGTH = 4096

const JOB_STATUSES = new Set<JobStatus>([
  'pending',
  'running',
  'succeeded',
  'failed',
  'interrupted',
  'cancelled',
])

const FIELD_LABELS: Record<string, string> = {
  text: '文本内容',
  lora_id: '模型',
  reference_asset_ids: '参考素材',
  caption: 'Caption',
  voice_caption: 'Voice Caption',
  style_caption: 'Style Caption',
  num_steps: '步数',
  seed: 'seed',
  max_ref_seconds: '参考上限',
  file: '文件',
}

export class ApiError extends Error {
  readonly status?: number

  constructor(message: string, status?: number, options?: ErrorOptions) {
    super(message, options)
    this.name = 'ApiError'
    this.status = status
  }
}

export function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError'
}

export function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message.trim()) {
    return error.message
  }
  return '发生了未知错误，请稍后重试。'
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isJobStatus(value: unknown): value is JobStatus {
  return typeof value === 'string' && JOB_STATUSES.has(value as JobStatus)
}

function isJobMode(value: unknown): value is JobMode {
  return value === 'fake' || value === 'irodori'
}

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === 'string'
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value)
}

function normalizeResultMetadata(value: unknown): JobResultMetadata | null {
  if (!isRecord(value)) {
    return null
  }

  const metadata: JobResultMetadata = {}

  if (isFiniteNumber(value.used_seed) || typeof value.used_seed === 'string') {
    metadata.used_seed = value.used_seed
  }
  if (isFiniteNumber(value.sample_rate)) {
    metadata.sample_rate = value.sample_rate
  }
  if (isFiniteNumber(value.audio_seconds)) {
    metadata.audio_seconds = value.audio_seconds
  }
  if (Array.isArray(value.messages)) {
    metadata.messages = value.messages.filter(
      (message): message is string => typeof message === 'string',
    )
  }

  if (isRecord(value.reference_summary)) {
    const summary = value.reference_summary
    if (
      isFiniteNumber(summary.selected_count) &&
      (summary.encoded_count === null || isFiniteNumber(summary.encoded_count)) &&
      (summary.max_ref_seconds === null ||
        isFiniteNumber(summary.max_ref_seconds))
    ) {
      const referenceSummary: JobReferenceSummary = {
        selected_count: summary.selected_count,
        encoded_count: summary.encoded_count as number | null,
        max_ref_seconds: summary.max_ref_seconds as number | null,
      }
      metadata.reference_summary = referenceSummary
    }
  }

  if (isRecord(value.effective_config)) {
    metadata.effective_config = value.effective_config
  }

  return metadata
}

function parseJob(value: unknown): Job | null {
  if (!isRecord(value)) {
    return null
  }

  if (
    typeof value.id !== 'string' ||
    typeof value.text !== 'string' ||
    !isJobStatus(value.status) ||
    !isJobMode(value.mode) ||
    typeof value.created_at !== 'string' ||
    !isNullableString(value.error) ||
    !isNullableString(value.audio_url)
  ) {
    return null
  }

  if (
    value.request_config !== undefined &&
    value.request_config !== null &&
    !isRecord(value.request_config)
  ) {
    return null
  }
  if (
    value.result_metadata !== undefined &&
    value.result_metadata !== null &&
    !isRecord(value.result_metadata)
  ) {
    return null
  }

  return {
    id: value.id,
    text: value.text,
    status: value.status,
    mode: value.mode,
    created_at: value.created_at,
    error: value.error,
    audio_url: value.audio_url,
    request_config: isRecord(value.request_config) ? value.request_config : null,
    result_metadata: normalizeResultMetadata(value.result_metadata),
  }
}

function parseCapabilities(value: unknown): InferenceCapabilities | undefined {
  if (!isRecord(value) || !isRecord(value.defaults) || !isRecord(value.runtime)) {
    return undefined
  }

  const defaults = value.defaults
  const runtime = value.runtime

  if (
    value.protocol_version !== 1 ||
    value.multi_reference !== true ||
    value.managed_synthesis !== true ||
    typeof value.model !== 'string' ||
    !(defaults.max_ref_seconds === null || isFiniteNumber(defaults.max_ref_seconds)) ||
    typeof runtime.loaded !== 'boolean' ||
    typeof runtime.loading !== 'boolean' ||
    typeof runtime.busy !== 'boolean'
  ) {
    return undefined
  }

  const family: BaseModelFamily | undefined =
    value.model_family === 'v4' || value.model_family === 'v5' ? value.model_family : undefined
  const features = isRecord(value.features)
    ? {
        voice_caption: value.features.voice_caption === true,
        style_caption: value.features.style_caption === true,
        inline_tags: value.features.inline_tags === true,
        continuation: value.features.continuation === true,
      }
    : undefined

  return {
    protocol_version: 1,
    model_family: family,
    model_variant: typeof value.model_variant === 'string' && value.model_variant.trim() ? value.model_variant.trim() : undefined,
    model_id: typeof value.model_id === 'string' && value.model_id.trim() ? value.model_id.trim() : undefined,
    model_name: typeof value.model_name === 'string' && value.model_name.trim() ? value.model_name.trim() : undefined,
    multi_reference: true,
    managed_synthesis: true,
    model: value.model,
    features,
    defaults: {
      max_ref_seconds: defaults.max_ref_seconds as number | null,
    },
    runtime: {
      loaded: runtime.loaded,
      loading: runtime.loading,
      busy: runtime.busy,
      checkpoint: typeof runtime.checkpoint === 'string' ? runtime.checkpoint : null,
      empty_cache_interval:
        typeof runtime.empty_cache_interval === 'number' &&
        Number.isInteger(runtime.empty_cache_interval) &&
        runtime.empty_cache_interval >= 0
          ? runtime.empty_cache_interval
          : undefined,
    },
  }
}

function parseRuntimeSettings(value: unknown): RuntimeSettingsState | undefined {
  if (!isRecord(value)) {
    return undefined
  }
  if (
    typeof value.empty_cache_interval !== 'number' ||
    !Number.isInteger(value.empty_cache_interval) ||
    value.empty_cache_interval < 0 ||
    typeof value.supports_live_update !== 'boolean' ||
    typeof value.applied_live !== 'boolean' ||
    typeof value.launch_mode !== 'string' ||
    typeof value.message !== 'string'
  ) {
    return undefined
  }
  const live =
    typeof value.live_empty_cache_interval === 'number' &&
    Number.isInteger(value.live_empty_cache_interval) &&
    value.live_empty_cache_interval >= 0
      ? value.live_empty_cache_interval
      : null
  return {
    empty_cache_interval: value.empty_cache_interval,
    live_empty_cache_interval: live,
    supports_live_update: value.supports_live_update,
    applied_live: value.applied_live,
    launch_mode: value.launch_mode,
    message: value.message,
  }
}

function parseBaseModels(value: unknown): BaseModelsState | undefined {
  if (!isRecord(value) || !Array.isArray(value.items)) {
    return undefined
  }
  const items: BaseModelItem[] = []
  for (const raw of value.items) {
    if (
      !isRecord(raw) ||
      typeof raw.id !== 'string' ||
      typeof raw.name !== 'string' ||
      (raw.family !== 'v4' && raw.family !== 'v5') ||
      typeof raw.available !== 'boolean'
    ) {
      continue
    }
    items.push({
      id: raw.id,
      name: raw.name,
      family: raw.family,
      variant: typeof raw.variant === 'string' && raw.variant.trim() ? raw.variant.trim() : raw.family,
      available: raw.available,
      error: typeof raw.error === 'string' ? raw.error : null,
    })
  }
  const activeFamily: BaseModelFamily =
    value.active_family === 'v5' ? 'v5' : 'v4'
  const activeVariant =
    typeof value.active_variant === 'string' && value.active_variant.trim()
      ? value.active_variant.trim()
      : activeFamily
  return {
    items,
    active_id: typeof value.active_id === 'string' ? value.active_id : null,
    active_name: typeof value.active_name === 'string' ? value.active_name : null,
    active_family: activeFamily,
    active_variant: activeVariant,
    active_checkpoint: typeof value.active_checkpoint === 'string' ? value.active_checkpoint : null,
    can_switch: value.can_switch === true,
    cannot_switch_reason:
      typeof value.cannot_switch_reason === 'string' ? value.cannot_switch_reason : null,
    switching: value.switching === true,
    target_id: typeof value.target_id === 'string' ? value.target_id : null,
    switch_error: typeof value.switch_error === 'string' ? value.switch_error : null,
    launch_mode: typeof value.launch_mode === 'string' ? value.launch_mode : 'external',
    owned: value.owned === true,
  }
}

function parseServiceStatus(value: unknown): ServiceStatus | null {
  if (!isRecord(value) || !isRecord(value.inference)) {
    return null
  }

  if (
    typeof value.service !== 'string' ||
    !isJobMode(value.mode) ||
    typeof value.database !== 'string' ||
    typeof value.inference.available !== 'boolean' ||
    typeof value.inference.kind !== 'string' ||
    typeof value.version !== 'string'
  ) {
    return null
  }

  const inference: ServiceStatus['inference'] = {
    available: value.inference.available,
    kind: value.inference.kind,
  }

  if (
    typeof value.inference.error === 'string' &&
    value.inference.error.trim()
  ) {
    inference.error = value.inference.error.trim()
  }

  const capabilities = parseCapabilities(value.inference.capabilities)
  if (capabilities) {
    inference.capabilities = capabilities
  }

  const baseModels = parseBaseModels(value.base_models)
  const runtimeSettings = parseRuntimeSettings(value.runtime_settings)

  return {
    service: value.service,
    mode: value.mode,
    database: value.database,
    inference,
    base_models: baseModels,
    runtime_settings: runtimeSettings,
    version: value.version,
  }
}

function parseLora(value: unknown): Lora | null {
  if (
    !isRecord(value) ||
    typeof value.id !== 'string' ||
    typeof value.name !== 'string' ||
    typeof value.available !== 'boolean'
  ) {
    return null
  }
  const modelFamily: BaseModelFamily | undefined =
    value.model_family === 'v4' || value.model_family === 'v5' ? value.model_family : undefined
  const modelVariant =
    typeof value.model_variant === 'string' && value.model_variant.trim()
      ? value.model_variant.trim()
      : undefined
  return { id: value.id, name: value.name, available: value.available,
    model_version: typeof value.model_version === 'string' ? value.model_version : undefined,
    model_family: modelFamily,
    model_variant: modelVariant,
    checkpoint: typeof value.checkpoint === 'string' ? value.checkpoint : undefined,
    relative_path: typeof value.relative_path === 'string' ? value.relative_path : undefined,
    family: typeof value.family === 'string' ? value.family : undefined,
    work: typeof value.work === 'string' ? value.work : undefined,
    run_id: typeof value.run_id === 'string' ? value.run_id : undefined,
    run_label: typeof value.run_label === 'string' ? value.run_label : undefined,
    is_default: typeof value.is_default === 'boolean' ? value.is_default : undefined }
}

function parseAsset(value: unknown): Asset | null {
  if (
    !isRecord(value) ||
    typeof value.id !== 'string' ||
    typeof value.name !== 'string' ||
    !isFiniteNumber(value.duration_seconds) ||
    !isFiniteNumber(value.sample_rate) ||
    !isFiniteNumber(value.channels) ||
    typeof value.audio_url !== 'string'
  ) {
    return null
  }

  return {
    id: value.id,
    name: value.name,
    duration_seconds: value.duration_seconds,
    sample_rate: value.sample_rate,
    channels: value.channels,
    audio_url: value.audio_url,
  }
}

function locationLabel(location: unknown): string {
  if (!Array.isArray(location)) {
    return ''
  }

  const fields = location
    .filter((part): part is string => typeof part === 'string')
    .filter((part) => part !== 'body' && part !== 'query' && part !== 'path')

  const field = fields[fields.length - 1]
  if (!field) {
    return ''
  }
  return FIELD_LABELS[field] ?? field
}

function detailMessage(detail: unknown): string | null {
  if (typeof detail === 'string' && detail.trim()) {
    return detail.trim()
  }

  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => {
        if (typeof item === 'string') {
          return item.trim()
        }
        if (!isRecord(item)) {
          return ''
        }

        const message =
          typeof item.msg === 'string'
            ? item.msg
            : typeof item.message === 'string'
              ? item.message
              : ''
        const prefix = locationLabel(item.loc)

        if (!message.trim()) {
          return ''
        }
        return prefix ? prefix + '：' + message.trim() : message.trim()
      })
      .filter((message) => message.length > 0)

    const uniqueMessages = [...new Set(messages)]
    return uniqueMessages.length > 0 ? uniqueMessages.join('；') : null
  }

  if (isRecord(detail)) {
    if (typeof detail.msg === 'string' && detail.msg.trim()) {
      return detail.msg.trim()
    }
    if (typeof detail.message === 'string' && detail.message.trim()) {
      return detail.message.trim()
    }
  }

  return null
}

function plainTextMessage(raw: string): string | null {
  const trimmed = raw.trim()
  if (!trimmed || trimmed.startsWith('<') || trimmed.length > 600) {
    return null
  }
  return trimmed
}

async function requestJson(path: string, init?: RequestInit): Promise<unknown> {
  const headers = new Headers(init?.headers)
  if (typeof init?.body === 'string' && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }

  let response: Response
  try {
    response = await fetch(path, { ...init, headers })
  } catch (error) {
    if (isAbortError(error)) {
      throw error
    }
    throw new ApiError(
      '无法连接到 Irodori 服务，请确认后端已启动后重试。',
      undefined,
      { cause: error },
    )
  }

  const raw = await response.text()
  let payload: unknown = null
  if (raw.trim()) {
    try {
      payload = JSON.parse(raw) as unknown
    } catch {
      payload = null
    }
  }

  if (!response.ok) {
    const detail = isRecord(payload) ? detailMessage(payload.detail) : null
    const fallback = detail ? null : plainTextMessage(raw)
    throw new ApiError(
      detail
        ? '请求未完成：' + detail
        : fallback
          ? '请求未完成：' + fallback
          : '请求失败（HTTP ' + String(response.status) + '）。',
      response.status,
    )
  }

  return payload
}

export async function fetchStatus(signal?: AbortSignal): Promise<ServiceStatus> {
  const payload = await requestJson(API_ROOT + '/status', { signal })
  const status = parseServiceStatus(payload)
  if (!status) {
    throw new ApiError('服务状态返回的数据格式不正确。')
  }
  return status
}

export async function selectBaseModel(
  modelId: string,
  signal?: AbortSignal,
): Promise<BaseModelsState & { restarted?: boolean }> {
  const payload = await requestJson(API_ROOT + '/base-models/select', {
    method: 'POST',
    body: JSON.stringify({ model_id: modelId }),
    signal,
  })
  const state = parseBaseModels(payload)
  if (!state) {
    throw new ApiError('切换底模返回的数据格式不正确。')
  }
  const restarted = isRecord(payload) && payload.restarted === true
  return { ...state, restarted }
}

export async function startBaseModel(signal?: AbortSignal): Promise<BaseModelsState> {
  const payload = await requestJson(API_ROOT + '/base-models/start', {
    method: 'POST',
    body: JSON.stringify({}),
    signal,
  })
  const state = parseBaseModels(payload)
  if (!state) {
    throw new ApiError('启动推理服务返回的数据格式不正确。')
  }
  return state
}

export async function updateRuntimeSettings(
  emptyCacheInterval: number,
  signal?: AbortSignal,
): Promise<RuntimeSettingsState> {
  const payload = await requestJson(API_ROOT + '/runtime-settings', {
    method: 'PATCH',
    body: JSON.stringify({ empty_cache_interval: emptyCacheInterval }),
    signal,
  })
  const state = parseRuntimeSettings(payload)
  if (!state) {
    throw new ApiError('更新显存缓存清理频率返回的数据格式不正确。')
  }
  return state
}

export async function fetchLoras(
  signal?: AbortSignal,
  options?: { refresh?: boolean },
): Promise<Lora[]> {
  const suffix = options?.refresh ? '?refresh=1' : ''
  const payload = await requestJson(API_ROOT + '/loras' + suffix, { signal })
  if (!isRecord(payload) || !Array.isArray(payload.items)) {
    throw new ApiError('模型列表返回的数据格式不正确。')
  }

  const items = payload.items.map(parseLora)
  if (items.some((item) => item === null)) {
    throw new ApiError('模型列表中含有无法识别的数据。')
  }
  return items as Lora[]
}

export async function fetchAssets(signal?: AbortSignal): Promise<Asset[]> {
  const payload = await requestJson(API_ROOT + '/assets', { signal })
  if (!isRecord(payload) || !Array.isArray(payload.items)) {
    throw new ApiError('素材列表返回的数据格式不正确。')
  }

  const items = payload.items.map(parseAsset)
  if (items.some((item) => item === null)) {
    throw new ApiError('素材列表中含有无法识别的数据。')
  }
  return items as Asset[]
}

export async function uploadAsset(
  file: File,
  signal?: AbortSignal,
): Promise<Asset> {
  const body = new FormData()
  body.append('file', file)

  const payload = await requestJson(API_ROOT + '/assets', {
    method: 'POST',
    body,
    signal,
  })
  const asset = parseAsset(payload)
  if (!asset) {
    throw new ApiError('上传接口返回的素材数据格式不正确。')
  }
  return asset
}

export async function fetchJobs(
  signal?: AbortSignal,
): Promise<Job[]> {
  const payload = await requestJson(API_ROOT + '/jobs', { signal })
  if (!isRecord(payload) || !Array.isArray(payload.items)) {
    throw new ApiError('任务列表返回的数据格式不正确。')
  }

  const items = payload.items.map(parseJob)
  if (items.some((item) => item === null)) {
    throw new ApiError('任务列表中含有无法识别的任务数据。')
  }
  return items as Job[]
}

export async function createJob(
  input: CreateJobInput,
  signal?: AbortSignal,
): Promise<Job> {
  const payload = await requestJson(API_ROOT + '/jobs', {
    method: 'POST',
    body: JSON.stringify(input),
    signal,
  })

  const job = parseJob(payload)
  if (!job) {
    throw new ApiError('服务返回的任务数据格式不正确。')
  }
  return job
}
