import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createRequire } from 'node:module'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const cache = new Map()
function load(relative, parent = fileURLToPath(new URL('../src/', import.meta.url))) {
  const filename = path.resolve(parent, relative.endsWith('.ts') ? relative : relative + '.ts')
  if (cache.has(filename)) return cache.get(filename).exports
  const module = { exports: {} }
  cache.set(filename, module)
  const source = ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText
  const localRequire = (id) => (id.startsWith('.') ? load(id, path.dirname(filename)) : require(id))
  new Function('module', 'exports', 'require', source)(module, module.exports, localRequire)
  return module.exports
}

const {
  appendUniqueIds,
  filterPresets,
  groupAssets,
  isPresetCompatible,
  partitionPresets,
  presetModelInfo,
  sameIdSequence,
} = load('voice-organization')

const loras = [
  { id: 'l-alpha-v4', name: 'Speaker Alpha', family: 'alpha', work: 'Work Alpha', available: true, model_family: 'v4', model_variant: 'v4-small' },
  { id: 'l-alpha-v5', name: 'Speaker Alpha', family: 'alpha', work: 'Work Alpha', available: true, model_family: 'v5', model_variant: 'v5-small' },
  { id: 'l-beta-v5', name: 'Speaker Beta', family: 'beta', work: 'Work Alpha', available: true, model_family: 'v5', model_variant: 'v5-small' },
  { id: 'l-gamma-v4', name: 'Speaker Gamma', family: 'gamma', work: 'Work Alpha', available: true, model_family: 'v4', model_variant: 'v4-small' },
  { id: 'l-delta-v4', name: 'Speaker Delta', family: 'delta', work: 'Work Alpha', available: true, model_family: 'v4', model_variant: 'v4-small' },
]

function makePreset(id, voice_name, name, lora_id, work = 'Work Alpha') {
  return {
    id,
    voice_name,
    name,
    work,
    version: 1,
    created_at: '',
    updated_at: '',
    config: {
      lora_id,
      reference_asset_ids: [],
      caption: '',
      voice_caption: '',
      style_caption: '',
      parameters: { num_steps: 40, seed: null, max_ref_seconds: null },
    },
  }
}

function makeAsset(id, name, duration_seconds = 4.0) {
  return { id, name, duration_seconds, sample_rate: 48000, channels: 1, audio_url: '/a/' + id }
}

test('partitions presets by active base model while keeping base-model presets compatible', () => {
  const presets = [
    makePreset('p-v4', 'Speaker Alpha', '默认', 'l-alpha-v4'),
    makePreset('p-v5', 'Speaker Alpha', 'v5 omote（营业）', 'l-alpha-v5'),
    makePreset('p-beta', 'Speaker Beta', 'v5 黄金参考', 'l-beta-v5'),
    makePreset('p-base', '通用', '基础模型', null),
  ]

  const v5 = partitionPresets(presets, loras, 'v5', 'v5-small')
  assert.deepEqual(v5.compatible.map((p) => p.id), ['p-v5', 'p-beta', 'p-base'])
  assert.deepEqual(v5.incompatible.map((p) => p.id), ['p-v4'])

  const v4 = partitionPresets(presets, loras, 'v4', 'v4-small')
  assert.deepEqual(v4.compatible.map((p) => p.id), ['p-v4', 'p-base'])
  assert.deepEqual(v4.incompatible.map((p) => p.id), ['p-v5', 'p-beta'])

  assert.equal(presetModelInfo(presets[1], loras).label, 'v5-Small')
  assert.equal(isPresetCompatible(presets[3], loras, 'v5', 'v5-small'), true)
})

test('filters presets by version tab and text query', () => {
  const presets = [
    makePreset('p-v4', 'Speaker Alpha', '默认', 'l-alpha-v4'),
    makePreset('p-v5-omote', 'Speaker Alpha', 'v5 omote（营业）', 'l-alpha-v5'),
    makePreset('p-beta', 'Speaker Beta', 'v5 黄金参考', 'l-beta-v5'),
  ]

  assert.deepEqual(
    filterPresets(presets, loras, { versionFilter: 'compatible', activeFamily: 'v5', activeVariant: 'v5-small' }).map((p) => p.id),
    ['p-v5-omote', 'p-beta'],
  )
  assert.deepEqual(
    filterPresets(presets, loras, { versionFilter: 'all', query: 'omote' }).map((p) => p.id),
    ['p-v5-omote'],
  )
  assert.deepEqual(
    filterPresets(presets, loras, { versionFilter: 'all', query: 'beta' }).map((p) => p.id),
    ['p-beta'],
  )
})

test('groups assets by character and track, pins selected LoRA character, and folds singletons', () => {
  const assets = [
    makeAsset('a1', 'beta_gold_02.wav', 3.1),
    makeAsset('a2', 'beta_gold_01.wav', 3.9),
    makeAsset('a3', 'alpha_omote_gold_01.wav', 5.4),
    makeAsset('a4', 'alpha_omote_gold_02.wav', 3.2),
    makeAsset('a5', 'alpha_honne_gold_01.wav', 7.3),
    makeAsset('a6', 'alpha(draft).wav', 14.2),
    makeAsset('a7', 'p1-gamma-1.wav', 6.6),
    makeAsset('a8', 'p1-gamma-2.wav', 6.6),
    makeAsset('a9', 'delta.wav', 24.3),
    makeAsset('a10', 'unmapped.wav', 25.2),
    makeAsset('a11', 'こんにちは！ 来てくれて、ありがとうございます.wav', 3.2),
  ]

  const groups = groupAssets(assets, loras, { selectedLoraId: 'l-beta-v5' })

  // Selected LoRA (beta) must be pinned first and marked recommended.
  assert.equal(groups[0].label, 'Speaker Beta · 黄金参考')
  assert.equal(groups[0].recommended, true)
  assert.deepEqual(groups[0].assets.map((a) => a.name), ['beta_gold_01.wav', 'beta_gold_02.wav'])
  assert.equal(Math.round(groups[0].totalDurationSeconds * 10), 70)

  // Alpha dual tracks + standalone clip are distinct clean groups.
  const labels = groups.map((g) => g.label)
  assert.ok(labels.includes('Speaker Alpha · omote（营业）'))
  assert.ok(labels.includes('Speaker Alpha · honne（本音）'))
  assert.ok(labels.includes('Speaker Alpha'))
  assert.ok(labels.includes('Speaker Gamma · p1 参考'))
  assert.ok(labels.includes('Speaker Delta'))

  // Unmapped standalone clips fold into 其他参考素材 at the end.
  const other = groups.at(-1)
  assert.equal(other.label, '其他参考素材')
  assert.equal(other.assets.length, 2)

  // Search narrows cleanly by character name or track.
  const searchAlpha = groupAssets(assets, loras, { query: 'honne' })
  assert.deepEqual(searchAlpha.map((g) => g.label), ['Speaker Alpha · honne（本音）'])
})

test('appendUniqueIds preserves existing order and avoids duplicates', () => {
  assert.deepEqual(appendUniqueIds(['a', 'b'], ['b', 'c', 'a', 'd']), ['a', 'b', 'c', 'd'])
  assert.equal(sameIdSequence(['a', 'b'], ['a', 'b']), true)
  assert.equal(sameIdSequence(['a', 'b'], ['b', 'a']), false)
})
