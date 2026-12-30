export type JobStatus =
  | 'pending'
  | 'running'
  | 'succeeded'
  | 'failed'
  | 'interrupted'
  | 'cancelled'

export type JobMode = 'fake' | 'irodori'

export interface JobReferenceSummary {
  selected_count: number
  encoded_count: number | null
  max_ref_seconds: number | null
}

export interface JobResultMetadata {
  used_seed?: string | number
  sample_rate?: number
  audio_seconds?: number
  messages?: string[]
  reference_summary?: JobReferenceSummary
  effective_config?: Record<string, unknown>
}

export interface Job {
  id: string
  text: string
  status: JobStatus
  mode: JobMode
  created_at: string
  error: string | null
  audio_url: string | null
  request_config: Record<string, unknown> | null
  result_metadata: JobResultMetadata | null
}

export interface JobsResponse {
  items: Job[]
}

export type BaseModelFamily = 'v4' | 'v5'

export interface BaseModelItem {
  id: string
  name: string
  family: BaseModelFamily
  variant: string
  available: boolean
  error: string | null
}

export interface BaseModelsState {
  items: BaseModelItem[]
  active_id: string | null
  active_name: string | null
  active_family: BaseModelFamily
  active_variant: string
  active_checkpoint: string | null
  can_switch: boolean
  cannot_switch_reason: string | null
  switching: boolean
  target_id: string | null
  switch_error: string | null
  launch_mode: string
  owned: boolean
}

export interface InferenceCapabilities {
  protocol_version: 1
  model_family?: BaseModelFamily
  model_variant?: string
  model_id?: string
  model_name?: string
  multi_reference: true
  managed_synthesis: true
  model: string
  features?: {
    voice_caption?: boolean
    style_caption?: boolean
    inline_tags?: boolean
    continuation?: boolean
  }
  defaults: {
    max_ref_seconds: number | null
  }
  runtime: {
    loaded: boolean
    loading: boolean
    busy: boolean
    checkpoint?: string | null
    empty_cache_interval?: number
  }
}

export interface RuntimeSettingsState {
  empty_cache_interval: number
  live_empty_cache_interval: number | null
  supports_live_update: boolean
  applied_live: boolean
  launch_mode: string
  message: string
}

export interface ServiceStatus {
  service: string
  mode: JobMode
  database: string
  inference: {
    available: boolean
    kind: string
    error?: string
    capabilities?: InferenceCapabilities
  }
  base_models?: BaseModelsState
  runtime_settings?: RuntimeSettingsState
  version: string
}

export interface Lora {
  id: string
  name: string
  available: boolean
  family?: string
  work?: string
  run_id?: string
  run_label?: string
  model_version?: string
  model_family?: BaseModelFamily
  model_variant?: string
  checkpoint?: string
  is_default?: boolean
  relative_path?: string
}

export interface Asset {
  id: string
  name: string
  duration_seconds: number
  sample_rate: number
  channels: number
  audio_url: string
}

export interface JobParameters {
  num_steps: number
  seed: string | null
  max_ref_seconds: number | null
}

export interface CreateJobInput {
  text: string
  lora_id: string | null
  reference_asset_ids: string[]
  caption: string
  parameters: JobParameters
}
