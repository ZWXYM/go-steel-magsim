"""Freeze a reviewed empirical loss law for a separate motor execution."""
import base64
import binascii
import hashlib
import io
import json
import math
import zipfile


VERSION = 'reviewed_motor_loss_snapshot_v1'
MODELS = ('nonnegative','fixed_classical')


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _archive(blob):
    # Read named members in memory. No extraction or native program is involved.
    if len(blob) > 100*1024*1024:
        raise ValueError('损耗来源包超过已有工作包大小限制')
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or sum(item.file_size for item in archive.infolist()) > 256*1024*1024:
            raise ValueError('损耗来源成员重复或超过已有工作包内容限制')
        manifest = json.loads(archive.read('manifest.json'))
        if manifest.get('version') != 'system_data_workpack_v5' or manifest.get('private_only') is not True:
            raise ValueError('损耗来源工作包版本不符')
        if set(names) != {'manifest.json',*manifest['files']}:
            raise ValueError('损耗来源清单未覆盖所有成员')
        files = {name:archive.read(name) for name in manifest['files']}
        if any(digest(raw) != manifest['files'][name] for name,raw in files.items()):
            raise ValueError('损耗来源包成员哈希不符')
        return files


def snapshot_bytes(blob, model):
    if model not in MODELS:
        raise ValueError('请选择已经复核的三项非负或固定 Kc 系数')
    raw = json.dumps(dict(version=VERSION,model=model,review_sha256=digest(blob),
                          review_zip_base64=base64.b64encode(blob).decode('ascii')),
                     sort_keys=True,allow_nan=False).encode('utf8')
    decode_snapshot(raw)
    return raw


def decode_snapshot(raw):
    try:
        data = json.loads(raw)
        if data['version'] != VERSION or data['model'] not in MODELS:
            raise ValueError('损耗候选快照版本或模型不符')
        blob = base64.b64decode(data['review_zip_base64'],validate=True)
        if digest(blob) != data['review_sha256']:
            raise ValueError('损耗候选来源包哈希不符')
        files = _archive(blob)
        report = json.loads(files['loss_model_review.json'])
        if (report['version'] != 'loss_model_external_review_v1' or report['observations_used_for_fitting'] is not False
                or report['motor_coefficients_changed'] is not False
                or digest(files['original/loss_table.csv']) != report['original']['sha256']
                or digest(files['source/catalog_reference.json']) != report['catalog_snapshot_sha256']
                or digest(files['source/frequency_fit.zip']) != report['source_fit']['sha256']
                or report['source_fit']['id'] != 'pack_'+report['source_fit']['sha256'][:16]):
            raise ValueError('损耗复核与原表或拟合来源不符')
        training = _archive(files['source/frequency_fit.zip'])
        fit = json.loads(training['frequency_loss_report.json'])
        if (fit['version'] != 'frequency_loss_validation_v4_shared_B_fit'
                or digest(training['original/loss_table.csv']) != fit['original']['sha256']
                or report['candidate_source'] != fit['source']
                or report['grade'].casefold() != fit['source']['reported_grade'].casefold()
                or report['grade'].casefold() != report['source']['reported_grade'].casefold()):
            raise ValueError('损耗拟合的牌号或原表不符')
        chosen = fit['shared_B_fit']['fits'][data['model']]
        coefficients = chosen['coefficients_mass']
        if (report['models'][data['model']]['coefficients_mass'] != coefficients
                or set(coefficients) != {'Kh','Kc','Ke'}
                or any(type(v) not in (int,float) or not math.isfinite(v) or v < 0 for v in coefficients.values())
                or not any(v > 0 for v in coefficients.values())):
            raise ValueError('损耗候选系数无效或与保存拟合不同')
        return dict(raw_catalog=files['source/catalog_reference.json'],review=report,fit=fit,chosen=chosen,
                    model=data['model'],review_sha256=data['review_sha256'])
    except (KeyError,TypeError,AttributeError,UnicodeError,zipfile.BadZipFile,binascii.Error,json.JSONDecodeError) as error:
        raise ValueError('损耗候选快照无法核对') from error


def apply_reviewed_loss(base, snapshot, raw):
    report, fit = snapshot['review'], snapshot['fit']
    if report['grade'].casefold() != base['grade'].casefold():
        raise ValueError('损耗候选与实际材料的牌号不符')
    shared = fit['shared_B_fit']
    frequencies = shared['training_frequencies_Hz']
    mass = snapshot['chosen']['coefficients_mass']
    coefficients = {key:value*base['density_kg_per_m3'] for key,value in mass.items()}
    if not all(math.isfinite(v) for v in coefficients.values()):
        raise ValueError('损耗候选质量与体积系数换算溢出')
    coefficients.update(Y=2,Kdc=0)
    return dict(base, reference_version=VERSION,reference_sha256=digest(raw),
                reference_kind='published_multifrequency_fit_with_external_review',
                reference_document=dict(filename=fit['source']['source_reference']),
                reference_direction=fit['source']['direction'],estimate_status='saved_shared_loss_candidate',
                coefficients=coefficients,mass_coefficients=mass,
                source_frequencies_Hz=frequencies,frequency_extrapolated=not min(frequencies)<=100<=max(frequencies),
                saved_fit_rmse_W_kg=None,source_warning='Published specimen law used as an engineering motor scenario; actual sheet identity and local waveform correspondence remain unverified.',
                coefficient_model=snapshot['model'],review_id='pack_'+snapshot['review_sha256'][:16],
                review_sha256=snapshot['review_sha256'],training_B_range_T=shared['training_B_range_T'],
                frequency_holdout=dict(frequency_Hz=fit['holdout_frequency_Hz'],
                                       mean_absolute_relative_pct=snapshot['chosen']['mean_absolute_relative_pct']),
                external_review=dict(source=report['source'],metrics=report['summary'][snapshot['model']],
                                     inside_points=report['inside_points'],extrapolated_points=report['extrapolated_points']))
