"""UI-independent batch service shared by the editor and external callers."""
from copy import deepcopy
from pathlib import Path
from uuid import uuid4
import os

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm.attributes import flag_modified

from .storage import Asset, Batch, Job, Preference, Project, utc_now
from .catalog import find_lora
from .configuration import Parameters, VoiceConfig, config_dict, freeze_config, merge_config, normalize_overrides
from .processing import Processing, prepare, reconcile, new_segment
from .batch_audio import retire, select_audio, remove_export, publish, expiry, sha

_WIN_BAD_PATH_CHARS = set('<>:"|?*')


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class BatchCreate(Strict):
    source: str = Field(default='', max_length=500000)
    config: VoiceConfig | None = None
    processing: Processing | None = None
    output_dir: str | None = Field(default=None, max_length=1000)


class Edit(Strict):
    revision: int = Field(ge=1)
    source: str | None = Field(default=None, max_length=500000)
    script: str | None = Field(default=None, max_length=500000)
    config: VoiceConfig | None = None
    processing: Processing | None = None
    output_dir: str | None = Field(default=None, max_length=1000)
    overrides: dict[str, dict] | None = None

    @model_validator(mode='after')
    def only_one_editor(self):
        if self.source is not None and self.script is not None:
            raise ValueError('原文和校对正文必须分开提交')
        return self


class Generate(Strict):
    revision: int = Field(ge=1)
    segment_ids: list[str] | None = None
    all: bool = False
    reroll: bool = False


class Resolve(Strict):
    revision: int = Field(ge=1)
    conflict_id: str
    choice: str
    segment_id: str | None = None


class Select(Strict):
    revision: int = Field(ge=1)
    job_id: str


class RestoreSegment(Strict):
    revision: int = Field(ge=1)
    segment_id: str


class Preferences(Strict):
    revision: int = Field(ge=1)
    config: VoiceConfig
    processing: Processing
    output_dir: str
    last_batch_id: str | None = None


class ReplacementRules(Strict):
    revision: int = Field(ge=1)
    persistent_rules: str = Field(max_length=20000)


def batch_document(row):
    """Read legacy compatible-API options through the same editable config, without a DB migration."""
    doc = deepcopy(row.document)
    runtime = doc.get('runtime_options', {})
    known = {key: value for key, value in runtime.items() if key in Parameters.model_fields}
    base_cfg = doc['config']
    if known:
        doc['config'] = config_dict(VoiceConfig.model_validate({**base_cfg,
            'parameters': {**known, **base_cfg['parameters']}}))
        doc['runtime_options'] = {key: value for key, value in runtime.items() if key not in known}
    else:
        doc['config'] = config_dict(VoiceConfig.model_validate(base_cfg))
    return doc


class BatchService:
    def __init__(self, app, lora_settings, mode, job_view):
        self.app, self.lora_settings, self.mode, self.job_view = app, lora_settings, mode, job_view

    def defaults(self, session):
        row = session.get(Preference, 'workbench')
        if row is None:
            row = Preference(id='workbench', revision=1, document={
                'config': config_dict(VoiceConfig()), 'processing': Processing().model_dump(),
                'output_dir': str(self.app.state.output_dir.parent / 'exports'), 'last_batch_id': None})
            session.add(row)
            session.flush()
        return row

    def output_path(self, value):
        path = Path(value).expanduser()
        if not value.strip() or not path.is_absolute() or '..' in path.parts:
            raise HTTPException(422, '请填写绝对输出目录')
        if os.name == 'nt':
            for part in path.parts[1:]:
                if any(ord(ch) < 32 or ch in _WIN_BAD_PATH_CHARS for ch in part):
                    raise HTTPException(422, '输出目录路径包含无效字符')
        return str(path)

    def validate(self, session, config, *, lora_cache=None, asset_cache=None):
        freeze_config(
            session,
            self.app.state.asset_dir,
            self.lora_settings,
            config,
            'validation',
            lora_cache=lora_cache,
            asset_cache=asset_cache,
        )

    def sanitize_inherited_config(self, session, config: dict) -> list[str]:
        """Drop stale assets/LoRA from saved defaults so missing disk files never brick new batches."""
        warnings: list[str] = []
        lora_id = config.get('lora_id')
        if lora_id is not None:
            lora = find_lora(self.lora_settings, lora_id)
            if not lora or not lora.get('available'):
                config['lora_id'] = None
                warnings.append('默认配置中的 LoRA 已不可用，新建批次已自动切回基础模型')
        asset_ids = list(config.get('reference_asset_ids') or [])
        if asset_ids:
            kept: list[str] = []
            missing = 0
            for aid in asset_ids:
                asset = session.get(Asset, aid)
                if asset and (self.app.state.asset_dir / asset.filename).is_file():
                    kept.append(aid)
                else:
                    missing += 1
            if missing:
                config['reference_asset_ids'] = kept
                warnings.append(f'默认配置中有 {missing} 个参考音频已缺失，新建批次已自动移除')
        return warnings

    def get(self, session, batch_id, revision=None):
        row = session.get(Batch, batch_id)
        if not row:
            raise HTTPException(404, '批次不存在')
        if revision is not None and row.revision != revision:
            raise HTTPException(409, '内容已被其他编辑更新，请保留草稿后重新加载')
        return row

    def view(self, session, row):
        doc = batch_document(row)
        jobs = list(session.scalars(select(Job).where(Job.workbench_batch_id == row.id).order_by(Job.created_at)))
        for s in [*doc['segments'], *doc.get('deleted_segments', [])]:
            s['effective_config'] = merge_config(doc['config'], s['overrides'])
            s['attempts'] = [{**self.job_view(j), 'stale': j.input_revision != s['input_revision']}
                             for j in jobs if j.segment_id == s['id']]
            selected = next((j for j in jobs if j.id == s['selected_job_id']), None)
            s['selected_stale'] = bool(selected and selected.input_revision != s['input_revision'])
            for key in ('machine_text', 'auto_select_job_id', 'output_sha256'):
                s.pop(key, None)
        return {'id': row.id, 'revision': row.revision, 'origin': row.origin,
                'created_at': row.created_at, 'updated_at': row.updated_at, **doc}

    def create(self, session, body, origin='workbench'):
        default = self.defaults(session).document
        inherited_warnings: list[str] = []
        if body.config is not None:
            config = config_dict(body.config)
        else:
            config = deepcopy(default['config'])
            inherited_warnings = self.sanitize_inherited_config(session, config)
        processing = body.processing.model_dump() if body.processing else deepcopy(default['processing'])
        directory = self.output_path(body.output_dir or default['output_dir'])
        self.validate(session, config)
        clean_source = body.source.replace('\x00', '')
        try:
            texts, warnings = prepare(clean_source, processing)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        all_warnings = [*inherited_warnings, *warnings]
        row = Batch(id=str(uuid4()), revision=1, origin=origin, created_at=utc_now(), updated_at=utc_now(),
                    document={'source': clean_source, 'config': config, 'processing': processing,
                              'output_dir': directory, 'segments': [new_segment(t) for t in texts],
                              'conflicts': [], 'warnings': all_warnings, 'deleted_segments': []})
        session.add(row)
        session.flush()
        return row

    def touch(self, row, doc):
        row.document, row.revision, row.updated_at = deepcopy(doc), row.revision + 1, utc_now()
        flag_modified(row, 'document')

    def edit(self, session, row, body):
        doc = batch_document(row)
        before = deepcopy(doc)
        removed = []
        if body.config:
            doc['config'] = config_dict(body.config)
        if body.processing:
            doc['processing'] = body.processing.model_dump()
        if body.output_dir is not None:
            doc['output_dir'] = self.output_path(body.output_dir)
        lora_cache: dict = {}
        asset_cache: dict = {}
        self.validate(session, doc['config'], lora_cache=lora_cache, asset_cache=asset_cache)
        if body.overrides is not None:
            by_id = {s['id']: s for s in doc['segments']}
            if set(body.overrides) - set(by_id):
                raise HTTPException(422, '单句设置不属于当前批次')
            for sid, overrides in body.overrides.items():
                by_id[sid]['overrides'] = normalize_overrides(doc['config'], overrides)
        clean_source = body.source.replace('\x00', '') if body.source is not None else None
        source_changed = clean_source is not None and clean_source != before['source']
        rules_changed = doc['processing'] != before['processing']
        if source_changed or rules_changed or body.script is not None:
            if clean_source is not None:
                doc['source'] = clean_source
            source_update = body.script is None
            try:
                if source_update:
                    texts, doc['warnings'] = prepare(doc['source'], doc['processing'])
                else:
                    clean_script = body.script.replace('\x00', '')
                    texts = [t.strip() for t in clean_script.splitlines() if t.strip()]
                    if len(texts) > 500 or any(len(t) > 4096 for t in texts):
                        raise ValueError('最多500句，每句最多4096字')
                doc['segments'], conflicts, removed = reconcile(doc['segments'], texts, source_update)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            retained_ids = {s['id'] for s in doc['segments']}
            replaced = {(c['kind'], tuple(c['segment_ids'])) for c in conflicts}
            doc['conflicts'] = [c for c in doc['conflicts'] if set(c['segment_ids']) <= retained_ids
                                and (c['kind'], tuple(c['segment_ids'])) not in replaced] + conflicts
            doc['deleted_segments'] = doc.get('deleted_segments', []) + removed
        old = {s['id']: s for s in before['segments']}
        base_config_changed = doc['config'] != before['config']
        validated_pairs: set[tuple] = {(doc['config'].get('lora_id'), tuple(doc['config'].get('reference_asset_ids', ())))}
        for s in doc['segments']:
            has_overrides = bool(s['overrides'])
            config = merge_config(doc['config'], s['overrides']) if has_overrides else doc['config']
            if has_overrides:
                pair = (config.get('lora_id'), tuple(config.get('reference_asset_ids', ())))
                if pair not in validated_pairs:
                    self.validate(session, config, lora_cache=lora_cache, asset_cache=asset_cache)
                    validated_pairs.add(pair)
            prior = old.get(s['id'])
            if prior:
                if s['text'] != prior['text']:
                    changed = True
                elif not has_overrides and not prior['overrides']:
                    changed = base_config_changed
                else:
                    prior_cfg = merge_config(before['config'], prior['overrides']) if prior['overrides'] else before['config']
                    changed = config != prior_cfg
                if changed:
                    s['input_revision'] += 1
                    s['auto_select_job_id'] = None
        # No file mutation until every new segment/config has validated successfully.
        for s in removed:
            s['deleted_effective_config'] = merge_config(before['config'], s['overrides'])
            retire(session, s['selected_job_id'])
            remove_export(s)
        self.touch(row, doc)
        if (before['output_dir'] != doc['output_dir'] or
                [s['id'] for s in before['segments']] != [s['id'] for s in doc['segments']]):
            for s in doc['segments']:
                job = session.get(Job, s['selected_job_id']) if s['selected_job_id'] else None
                if job and job.audio_file and not job.purged:
                    try:
                        publish(row, s, job, self.app.state.output_dir)
                    except OSError as exc:
                        s['output_error'] = f'输出写入失败：{exc}'
            row.document = deepcopy(doc)
            flag_modified(row, 'document')

    def generate(self, session, row, body, priority=0):
        supervisor = getattr(self.app.state, 'inference_supervisor', None)
        if supervisor is not None and supervisor.switching:
            raise HTTPException(409, '正在切换底模，请等待推理服务就绪后再提交生成')
        doc = batch_document(row)
        ids = body.segment_ids
        if ids is not None and (len(set(ids)) != len(ids) or set(ids) - {s['id'] for s in doc['segments']}):
            raise HTTPException(422, '台词ID重复或不属于当前批次')
        selected = [s for s in doc['segments'] if ids is None or s['id'] in ids]
        if body.reroll and len(selected) != 1:
            raise HTTPException(422, '单句重抽需要指定一句')
        submission, jobs = str(uuid4()), []
        active_segment_ids = set(session.scalars(
            select(Job.segment_id).where(Job.workbench_batch_id == row.id, Job.status.in_(['pending', 'running']))
        ))
        chosen_ids = [s['selected_job_id'] for s in selected if s['selected_job_id']]
        chosen_by_id = (
            {j.id: j for j in session.scalars(select(Job).where(Job.id.in_(chosen_ids)))}
            if chosen_ids else {}
        )
        lora_cache: dict = {}
        asset_cache: dict = {}
        for s in selected:
            if s['id'] in active_segment_ids:
                if body.reroll:
                    raise HTTPException(409, '这句已有生成任务')
                continue
            chosen = chosen_by_id.get(s['selected_job_id']) if s['selected_job_id'] else None
            if (not body.all and not body.reroll and chosen and chosen.status == 'succeeded'
                    and chosen.input_revision == s['input_revision'] and not chosen.purged):
                continue
            if not s['text'].strip():
                raise HTTPException(422, '不能生成空台词')
            eff_cfg = merge_config(doc['config'], s['overrides']) if s['overrides'] else doc['config']
            config = freeze_config(
                session,
                self.app.state.asset_dir,
                self.lora_settings,
                eff_cfg,
                s['text'],
                lora_cache=lora_cache,
                asset_cache=asset_cache,
            )
            config['origin'] = row.origin
            if 'generation_purpose' in doc:
                config['generation_purpose'] = doc['generation_purpose']
            if snapshot := doc.get('preset_snapshot'):
                config['preset_id'] = snapshot['id']
                config['preset_version'] = snapshot['version']
                config['preset_snapshot'] = deepcopy(snapshot)
            config['runtime_options'] = deepcopy(doc.get('runtime_options', {}))
            config['speed'] = doc.get('speed', 1)
            job = Job(id=str(uuid4()), text=s['text'], status='pending', mode=self.mode, created_at=utc_now(),
                      request_config=config, workbench_batch_id=row.id, segment_id=s['id'],
                      input_revision=s['input_revision'], batch_id=submission, priority=max(priority, int(body.reroll)), purged=0)
            s['auto_select_job_id'] = job.id
            session.add(job)
            jobs.append(job)
        if not selected:
            raise HTTPException(422, '没有可生成的台词')
        row.document = doc
        session.flush()
        return {'items': [self.job_view(j) for j in jobs], 'batch_id': submission}

    def cancel(self, session, row):
        jobs = list(session.scalars(select(Job).where(Job.workbench_batch_id == row.id, Job.status == 'pending')))
        for j in jobs:
            j.status = 'cancelled'
        return {'cancelled': len(jobs)}

    def migrate_projects(self, session):
        # Preserve original tables, IDs and jobs. Import a readable batch copy once.
        if session.get(Preference, 'legacy_imported'):
            return
        for project in session.scalars(select(Project)):
            if session.get(Batch, project.id):
                continue
            original = project.document
            segments = []
            for old in original['segments']:
                s = new_segment(old['text'], merge_config(old['snapshot']['config'], old['overrides']))
                s.update({k: old.get(k) for k in ('id', 'input_revision', 'selected_job_id', 'auto_select_job_id')})
                segments.append(s)
            row = Batch(id=project.id, revision=1, origin='workbench', created_at=project.created_at,
                updated_at=project.updated_at, document={'source': '\n'.join(s['text'] for s in segments),
                'config': config_dict(VoiceConfig()), 'processing': Processing(merge_short=False).model_dump(),
                'output_dir': self.defaults(session).document['output_dir'], 'segments': segments,
                'conflicts': [], 'warnings': ['从旧版记录恢复'], 'deleted_segments': []})
            session.add(row)
            session.flush()
            for j in session.scalars(select(Job).where(Job.project_id == project.id)):
                j.workbench_batch_id = row.id
                if j.audio_file and (self.app.state.output_dir / j.audio_file).is_file():
                    j.result_metadata = {**(j.result_metadata or {}), 'audio_sha256': sha(self.app.state.output_dir / j.audio_file)}
                    if j.id not in {s['selected_job_id'] for s in segments}:
                        j.expires_at = expiry()
        session.add(Preference(id='legacy_imported', revision=1, document={}))


def register_batch_routes(app, lora_settings, mode, job_view):
    service = BatchService(app, lora_settings, mode, job_view)
    app.state.batch_service = service
    router = APIRouter(prefix='/api/v1')

    def saved_rules(session):
        row=session.get(Preference,'replacement-rules')
        if row is None:
            initial=service.defaults(session).document['processing'].get('persistent_rules','')
            row=Preference(id='replacement-rules',revision=1,document={'persistent_rules':initial})
            session.add(row)
            session.flush()
        return row

    @router.get('/replacement-rules')
    def read_rules():
        with app.state.sessions() as session:
            row = session.get(Preference, 'replacement-rules')
            if row is not None:
                return {'revision': row.revision, **row.document}
        with app.state.write_lock, app.state.sessions.begin() as session:
            row = saved_rules(session)
            return {'revision': row.revision, **row.document}

    @router.put('/replacement-rules')
    def save_rules(body: ReplacementRules):
        from .processing import replacement_rules
        try:
            replacement_rules(body.persistent_rules)
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from exc
        with app.state.write_lock,app.state.sessions.begin() as session:
            row=saved_rules(session)
            if row.revision!=body.revision:
                raise HTTPException(409,'长期规则已在其他页面更新，请重新载入后再保存')
            row.document={'persistent_rules':body.persistent_rules}
            row.revision+=1
            return {'revision':row.revision,**row.document}

    @router.get('/preferences')
    def preferences():
        with app.state.sessions() as session:
            row = session.get(Preference, 'workbench')
            if row is not None:
                doc = dict(row.document)
                doc['config'] = config_dict(VoiceConfig.model_validate(doc['config']))
                return {'revision': row.revision, **doc}
        with app.state.write_lock, app.state.sessions.begin() as session:
            row = service.defaults(session)
            doc = dict(row.document)
            doc['config'] = config_dict(VoiceConfig.model_validate(doc['config']))
            return {'revision': row.revision, **doc}

    @router.put('/preferences')
    def save_preferences(body: Preferences):
        with app.state.write_lock, app.state.sessions.begin() as session:
            row = service.defaults(session)
            if row.revision != body.revision:
                raise HTTPException(409, '默认设置已更新，请保留当前设置后重新加载')
            service.validate(session, config_dict(body.config))
            if body.last_batch_id:
                service.get(session, body.last_batch_id)
            row.document = {**body.model_dump(exclude={'revision'}), 'config': config_dict(body.config),
                            'output_dir': service.output_path(body.output_dir)}
            row.revision += 1
            return {'revision': row.revision, **row.document}

    @router.post('/batches', status_code=201)
    def create(body: BatchCreate):
        with app.state.write_lock, app.state.sessions.begin() as session:
            return service.view(session, service.create(session, body))

    @router.get('/batches')
    def history(
        search: str = '',
        limit: int | None = Query(default=None, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        origin_not: str | None = None,
        include_source: bool = True,
    ):
        with app.state.sessions() as session:
            base_stmt = select(Batch).order_by(Batch.updated_at.desc())
            count_stmt = select(func.count(Batch.id))
            if origin_not:
                base_stmt = base_stmt.where(Batch.origin != origin_not)
                count_stmt = count_stmt.where(Batch.origin != origin_not)
            needle = search.casefold()
            if not needle:
                total = int(session.scalar(count_stmt) or 0)
                page_stmt = base_stmt.offset(offset)
                if limit is not None:
                    page_stmt = page_stmt.limit(limit)
                page = list(session.scalars(page_stmt))
            else:
                matched: list[Batch] = []
                for row in session.scalars(base_stmt):
                    doc = row.document
                    if needle in (doc['source'] + '\n' + '\n'.join(s['text'] for s in doc['segments'])).casefold():
                        matched.append(row)
                total = len(matched)
                page = matched[offset:offset + limit] if limit is not None else matched[offset:]
            has_more = (offset + len(page)) < total
            page_ids = [row.id for row in page]
            jobs_by_batch: dict[str, list[tuple]] = {}
            if page_ids:
                job_rows = session.execute(
                    select(Job.workbench_batch_id, Job.id, Job.input_revision, Job.status)
                    .where(Job.workbench_batch_id.in_(page_ids))
                ).all()
                for bid, jid, irev, st in job_rows:
                    jobs_by_batch.setdefault(bid, []).append((jid, irev, st))
            result = []
            for row in page:
                doc = row.document
                bjobs = jobs_by_batch.get(row.id, ())
                job_revs = {jid: irev for jid, irev, _ in bjobs}
                active_count = sum(1 for _, _, st in bjobs if st in ('pending', 'running'))
                completed_count = sum(
                    1
                    for s in doc['segments']
                    if s['selected_job_id'] and job_revs.get(s['selected_job_id']) == s['input_revision']
                )
                src_text = doc['source'] if include_source else doc['source'][:200]
                result.append({
                    'id': row.id,
                    'origin': row.origin,
                    'source': src_text,
                    'generation_purpose': doc.get('generation_purpose'),
                    'preview': next((s['text'][:80] for s in doc['segments']), doc['source'][:80]),
                    'updated_at': row.updated_at,
                    'segment_count': len(doc['segments']),
                    'completed_count': completed_count,
                    'active_count': active_count,
                })
            return {'items': result, 'total': total, 'has_more': has_more}

    @router.get('/batches/{bid}')
    def read(bid: str):
        with app.state.sessions() as session:
            return service.view(session, service.get(session, bid))

    @router.put('/batches/{bid}')
    def edit(bid: str, body: Edit):
        with app.state.write_lock, app.state.sessions.begin() as session:
            row = service.get(session, bid, body.revision)
            service.edit(session, row, body)
            return service.view(session, row)

    @router.post('/batches/{bid}/generate', status_code=202)
    def generate(bid: str, body: Generate):
        with app.state.write_lock, app.state.sessions.begin() as session:
            return service.generate(session, service.get(session, bid, body.revision), body)

    @router.post('/batches/{bid}/cancel')
    def cancel(bid: str):
        with app.state.write_lock, app.state.sessions.begin() as session:
            return service.cancel(session, service.get(session, bid))

    @router.post('/batches/{bid}/resolve')
    def resolve(bid: str, body: Resolve):
        with app.state.write_lock, app.state.sessions.begin() as session:
            row = service.get(session, bid, body.revision)
            doc = batch_document(row)
            conflict = next((c for c in doc['conflicts'] if c['id'] == body.conflict_id), None)
            if not conflict or body.choice not in ('keep', 'replace'):
                raise HTTPException(422, '请选择有效冲突及处理方式')
            segment = next((s for s in doc['segments'] if s['id'] in conflict['segment_ids']), None)
            if not segment:
                raise HTTPException(409, '冲突对应台词已经改变，请重新加载')
            if body.choice == 'replace':
                if conflict['kind'] == 'source':
                    group = [s for s in doc['segments'] if s['id'] in conflict['segment_ids']]
                    replacement, setting_conflicts, removed = reconcile(group,
                        [t for t in conflict['after'].splitlines() if t.strip()], False)
                    position = doc['segments'].index(group[0])
                    doc['segments'] = [s for s in doc['segments'] if s['id'] not in conflict['segment_ids']]
                    doc['segments'][position:position] = replacement
                    for s in replacement:
                        s['input_revision'] += 1
                        s['machine_text'] = s['text']
                        s['auto_select_job_id'] = None
                    for s in removed:
                        retire(session, s['selected_job_id'])
                        remove_export(s)
                    doc['deleted_segments'].extend(removed)
                    doc['conflicts'].extend(setting_conflicts)
                else:
                    choice = next((c for c in conflict['choices'] if c['segment_id'] == body.segment_id), None)
                    if not choice:
                        raise HTTPException(422, '请选择要保留的单句设置')
                    segment['overrides'] = choice['overrides']
                    segment['input_revision'] += 1
                    segment['auto_select_job_id'] = None
            doc['conflicts'].remove(conflict)
            service.touch(row, doc)
            return service.view(session, row)

    @router.post('/batches/{bid}/segments/{sid}/select')
    def choose(bid: str, sid: str, body: Select):
        with app.state.write_lock, app.state.sessions.begin() as session:
            row = service.get(session, bid, body.revision)
            doc = batch_document(row)
            segment = next((s for s in doc['segments'] if s['id'] == sid), None)
            job = session.get(Job, body.job_id)
            if (not segment or not job or job.workbench_batch_id != bid or job.segment_id != sid
                    or job.status != 'succeeded' or job.purged or job.input_revision != segment['input_revision']):
                raise HTTPException(422, '只能选择当前输入的有效成功版本')
            row.document = doc
            select_audio(session, row, segment, job, app.state.output_dir)
            service.touch(row, doc)
            return service.view(session, row)

    @router.post('/batches/{bid}/open-output')
    def open_output(bid: str):
        with app.state.sessions() as session:
            directory = Path(service.get(session, bid).document['output_dir'])
        directory.mkdir(parents=True, exist_ok=True)
        if os.name != 'nt':
            raise HTTPException(409, '此操作仅支持本机 Windows')
        os.startfile(str(directory))
        return {'opened': True}

    @router.post('/batches/{bid}/segments/{sid}/open-output')
    def open_segment_output(bid: str, sid: str):
        with app.state.sessions() as session:
            row = service.get(session, bid)
            segment = next((s for s in row.document['segments'] if s['id'] == sid), None)
            if not segment or not segment.get('output_path'):
                raise HTTPException(404, '这句还没有已输出的音频')
            path = Path(segment['output_path'])
        if not path.is_file():
            raise HTTPException(404, '输出文件已移动或删除')
        if os.name != 'nt':
            raise HTTPException(409, '此操作仅支持本机 Windows')
        import subprocess
        # Explorer's /select opens the containing folder and highlights this audio.
        subprocess.Popen(['explorer.exe', f'/select,{path}'])
        return {'opened': True}

    @router.post('/batches/{bid}/restore-segment')
    def restore_segment(bid: str, body: RestoreSegment):
        with app.state.write_lock, app.state.sessions.begin() as session:
            row = service.get(session, bid, body.revision)
            doc = batch_document(row)
            entry = next((s for s in doc.get('deleted_segments', []) if s['id'] == body.segment_id), None)
            if not entry or any(s['id'] == body.segment_id for s in doc['segments']):
                raise HTTPException(422, '未找到可恢复台词')
            if len(doc['segments']) >= 500:
                raise HTTPException(422, '最多500句')
            doc['deleted_segments'].remove(entry)
            entry['auto_select_job_id'] = None
            if entry.get('deleted_effective_config'):
                entry['overrides'] = entry.pop('deleted_effective_config')
            service.validate(session, merge_config(doc['config'], entry['overrides']))
            doc['segments'].append(entry)
            row.document = doc
            job = session.get(Job, entry['selected_job_id']) if entry['selected_job_id'] else None
            if job and not job.purged and job.audio_file and job.input_revision == entry['input_revision']:
                select_audio(session, row, entry, job, app.state.output_dir)
            service.touch(row, doc)
            return service.view(session, row)

    @router.get('/queue')
    def queue():
        with app.state.sessions() as session:
            return {'items': [job_view(j) for j in session.scalars(select(Job).where(Job.status.in_(['pending', 'running']))
                .order_by(Job.priority.desc(), Job.created_at, Job.id))]}

    app.include_router(router)
    return service
