"""Texture -> engineering B-H curves -> AEDT-ready material records.

Two engines give the RD/TD curves of a texture x = (q, theta0, s, Si):

- ``generator``: the correlation model on the grain-response library (exact
  thesis definition, about 0.1 s per texture);
- ``surrogate``: a trained XGBoost predictor (milliseconds, used for scans).

Every evaluation reports the support distance to the reference grades, whether
it is inside the trusted support (<= SUPPORT_MAX), B at 800 A/m and the nearest
reference grade. A material record freezes the curves, the AEDT-cleaned B-H
tables and an .amat file, so motor cases can refer to it by id.
"""
import csv
import io
import math

import numpy as np

from modules.codesign_equilibrium import MU0
from modules.codesign_library import DIRS
from modules.codesign_model import GRADES, J_CAP, PARAM_NAMES, nearest_grade
from modules.codesign_store import RecordStore, utc_now, write_text_lf
from modules.codesign_surrogate import SUPPORT_MAX, support_distance

INPUT_LIMITS = dict(q=(0.0, 1.0), theta0_deg=(0.0, 45.0), s_deg=(0.5, 45.0), Si_pct=(0.0, 6.5))
VERIFIED_B800_RD = (1.822, 1.985)   # RD B800 range of the grades with verified motor results (thesis 4.4)
THICKNESS_MM = {'B23': 0.23, 'B27': 0.27, 'B30': 0.30}


def parse_texture(data):
    """(q, theta0, s, Si) from a dict with PARAM_NAMES keys or a 4-sequence."""
    if isinstance(data, dict):
        try:
            x = [data[k] for k in PARAM_NAMES]
        except KeyError as exc:
            raise ValueError('织构参数缺少 ' + str(exc)) from None
    else:
        x = list(data)
    if len(x) != 4 or any(isinstance(v, bool) for v in x):
        raise ValueError('织构参数需为 q、θ0、s、Si 四个数')
    try:
        x = [float(v) for v in x]
    except (TypeError, ValueError):
        raise ValueError('织构参数必须是数字') from None
    for v, name in zip(x, PARAM_NAMES):
        lo, hi = INPUT_LIMITS[name]
        if not math.isfinite(v) or not lo <= v <= hi:
            raise ValueError(f'{name} 超出允许范围 {lo}–{hi}')
    return tuple(x)


def aedt_bh(H, B):
    """B-H table AEDT accepts: starts at (0, 0), strictly increasing, dB/dH >= 1.0001 mu0 per segment.

    Same rule as maxwell_runs/scripts/motor2_materials.py (AEDT extrapolates with mu0
    beyond the last point and rejects a curve whose slope falls below mu0)."""
    a = np.column_stack([np.asarray(H, float), np.asarray(B, float)])
    a = a[np.isfinite(a).all(axis=1)]
    a = a[np.argsort(a[:, 0], kind='stable')]
    if len(a) == 0 or a[0, 0] != 0:
        a = np.vstack([[0.0, 0.0], a])
    a[0] = (0.0, 0.0)
    keep = [0]
    for i in range(1, len(a)):
        if a[i, 0] > a[keep[-1], 0]:
            keep.append(i)
    a = a[keep].copy()
    for i in range(1, len(a)):
        a[i, 1] = max(a[i, 1], a[i - 1, 1] + 1.0001 * MU0 * (a[i, 0] - a[i - 1, 0]))
    return a


def straight_start(table):
    """B-H table for the motor solve: the points below the field of maximum B/H are dropped, so the curve leaves
    the origin as a straight line and the permeability never rises with H. Catalogue and model curves are
    S-shaped below about 20 A/m, which makes the Newton iteration of Maxwell oscillate. Higher fields are unchanged."""
    t = [tuple(p) for p in table]
    k = max(range(1, len(t)), key=lambda i: t[i][1] / t[i][0])
    return [t[0]] + t[k:]


def bh_csv_text(table):
    out = io.StringIO()
    out.write('H_A_per_m,B_T\n')
    for h, b in table:
        out.write(f'{h:.6g},{b:.6g}\n')
    return out.getvalue()


def _points(table):
    return 'Points[{}: {}]'.format(2 * len(table), ', '.join(f'{h:.6g}, {b:.6g}' for h, b in table))


def amat_text(name, rd, td, nd_mu_r=1000.0, density=7650.0):
    """AEDT material library text with anisotropic nonlinear RD/TD curves and no core-loss model.

    The curves are written exactly as given (already AEDT-cleaned); no calibration is applied."""
    comp = lambda k, table: (f"\t\t$begin 'component{k}'\n\t\t\t'property_type'='nonlinear'\n"
                             f"\t\t\t'BTypeForSingleCurve'='Normal'\n\t\t\t'HUnit'='A_per_meter'\n\t\t\t'BUnit'='tesla'\n"
                             f"\t\t\t'IsTemperatureDependent'=false\n\t\t\t$begin 'BHCoordinates'\n\t\t\t\tDimUnits('', '')\n"
                             f"\t\t\t\t{_points(table)}\n\t\t\t$end 'BHCoordinates'\n\t\t$end 'component{k}'\n")
    return (f"# Maxwell material library - {name}\n"
            "# Texture co-design material: component1 = RD, component2 = TD, component3 = ND (scalar mu_r).\n"
            "# No core-loss coefficients: loss of this material is not modelled.\n\n"
            f"$begin '{name}'\n\t'CoordinateSystemType'='Cartesian'\n\t'BulkOrSurface'='Bulk'\n"
            "\t$begin 'PhysicsTypes'\n\t\tset('Electromagnetic')\n\t$end 'PhysicsTypes'\n"
            "\t'permittivity'='1'\n\t$begin 'permeability'\n\t\t'property_type'='AnisoProperty'\n"
            + comp(1, rd) + comp(2, td) +
            f"\t\t'component3'='{nd_mu_r:.0f}'\n\t$end 'permeability'\n\t'conductivity'='0'\n"
            f"\t'mass_density'='{density:.0f}'\n$end '{name}'\n")


def b800(H, B):
    return float(np.interp(800.0, H, B))


class TextureEvaluator:
    """Evaluate textures with the generator or a surrogate; never silently switches engine."""

    def __init__(self, reference, library=None, surrogate=None):
        self.reference, self.library, self.surrogate = reference, library, surrogate
        self.grade_params = [reference.params[g] for g in GRADES]
        self._generator = None

    @property
    def engines(self):
        return [e for e, ok in (('generator', self.library is not None), ('surrogate', self.surrogate is not None)) if ok]

    def generator(self):
        if self.library is None:
            raise ValueError('晶粒响应库未导入；请先导入 library.npz（见文档）')
        if self._generator is None:
            from modules.codesign_model import CorrelationModel
            self._generator = CorrelationModel(self.reference, self.library)
        return self._generator

    def curves(self, X, engine):
        X = np.atleast_2d(np.asarray(X, float))
        if engine == 'generator':
            g = self.generator()
            return np.array([g.predict(x) for x in X])
        if engine == 'surrogate':
            if self.surrogate is None:
                raise ValueError('尚无可用的快速代理模型；请先训练或导入')
            curves, _ = self.surrogate.predict(X)
            return curves
        raise ValueError('未知计算方式：' + str(engine))

    def describe(self, x, B):
        H = self.reference.H
        dist = support_distance(x, self.grade_params)
        b_rd, b_td = b800(H, B[0]), b800(H, B[1])
        lo, hi = VERIFIED_B800_RD
        ng = nearest_grade(self.reference, x)
        return dict(texture=dict(zip(PARAM_NAMES, map(float, x))), support_distance=dist,
                    in_support=dist <= SUPPORT_MAX, B800_RD_T=b_rd, B800_TD_T=b_td,
                    in_verified_B800=lo <= b_rd <= hi, trusted=dist <= SUPPORT_MAX and lo <= b_rd <= hi,
                    nearest_grade=ng['grade'], nearest_grade_distance=ng['standardized_distance'])

    def evaluate(self, x, engine='generator'):
        x = parse_texture(x)
        B = self.curves([x], engine)[0]
        out = self.describe(x, B)
        out.update(engine=engine, H_A_per_m=self.reference.H.tolist(),
                   B_T={d: B[i].tolist() for i, d in enumerate(DIRS)})
        return out

    def scan(self, X, engine='surrogate'):
        X = np.atleast_2d(np.asarray(X, float))
        curves = self.curves(X, engine)
        return [self.describe(tuple(x), B) for x, B in zip(X, curves)]


class TextureMaterials:
    """Frozen material records tmat_* (curves, AEDT tables, .amat)."""

    def __init__(self, root):
        self.store = RecordStore(root, 'tmat')

    def create(self, evaluator, x, name, engine='generator', thickness_mm=None, note=''):
        if not isinstance(name, str) or not name.strip() or len(name) > 60:
            raise ValueError('材料名需为 1–60 个字符')
        name = name.strip()
        safe = ''.join(c if c.isalnum() or c in '-_' else '_' for c in name)
        if not safe or safe != name:
            raise ValueError('材料名只能包含字母、数字、- 和 _（AEDT 材料名）')
        if any(self.store.manifest(i, verify=False).get('name') == name for i in self.store.ids()):
            raise ValueError('已有同名材料：' + name)
        ev = evaluator.evaluate(x, engine)
        H = np.array(ev['H_A_per_m'])
        if thickness_mm is None:
            thickness_mm = THICKNESS_MM.get(ev['nearest_grade'][:3], 0.27)
        thickness_mm = float(thickness_mm)
        if not 0.1 <= thickness_mm <= 1.0:
            raise ValueError('厚度需为 0.1–1.0 mm')
        record_id, folder = self.store.new()
        files = ['curves.csv', 'bh_RD.csv', 'bh_TD.csv', 'material.amat']
        with open(folder / 'curves.csv', 'w', newline='', encoding='utf-8') as stream:
            w = csv.writer(stream, lineterminator='\n')
            w.writerow(['H_A_per_m', 'B_RD_T', 'B_TD_T'])
            for i, h in enumerate(H):
                w.writerow([f'{h:.6g}', f"{ev['B_T']['RD'][i]:.6g}", f"{ev['B_T']['TD'][i]:.6g}"])
        tables = {}
        for d in DIRS:
            tables[d] = aedt_bh(H, ev['B_T'][d])
            write_text_lf(folder / f'bh_{d}.csv', bh_csv_text(tables[d]))
        write_text_lf(folder / 'material.amat', amat_text(name, tables['RD'], tables['TD']))
        manifest = dict(id=record_id, kind='texture_material', name=name, created_utc=utc_now(), note=str(note)[:500],
                        engine=engine, engine_identity=evaluator_identity(evaluator, engine),
                        thickness_mm=thickness_mm, saturation_polarization_cap_T=J_CAP,
                        aedt_curve_rule='start (0,0); strictly increasing; dB/dH >= 1.0001 mu0',
                        motor_curve_semantics='电机算例可只用轧向曲线（各向同性），也可同时用轧向和横向曲线（各向异性，轧向沿插片长边）；不含铁损模型',
                        amat_content='RD/TD 各向异性非线性 B-H（component1=RD, component2=TD, ND μr=1000），不含铁损系数',
                        **{k: ev[k] for k in ('texture', 'support_distance', 'in_support', 'B800_RD_T', 'B800_TD_T',
                                              'in_verified_B800', 'trusted', 'nearest_grade', 'nearest_grade_distance')})
        return self.store.freeze(folder, manifest, files)

    def list(self):
        out = []
        for i in self.store.ids():
            try:
                out.append(self.store.manifest(i, verify=False))
            except (ValueError, OSError) as exc:
                out.append(dict(id=i, error=str(exc)))
        return out

    def get(self, record_id):
        m = self.store.manifest(record_id)
        with open(self.store.file(record_id, 'curves.csv'), encoding='utf-8') as stream:
            rows = list(csv.DictReader(stream))
        m['curves'] = dict(H_A_per_m=[float(r['H_A_per_m']) for r in rows],
                           B_T={d: [float(r[f'B_{d}_T']) for r in rows] for d in DIRS})
        return m


def evaluator_identity(evaluator, engine):
    ident = dict(reference_sha256=evaluator.reference.sha256)
    if engine == 'generator' and evaluator.library is not None:
        ident['library_sha256'] = evaluator.library.sha256
        g = evaluator.generator()
        ident['ridge_lambda'] = g.lam
    if engine == 'surrogate' and evaluator.surrogate is not None:
        ident['surrogate_sha256'] = evaluator.surrogate.sha256
        ident['surrogate_id'] = getattr(evaluator.surrogate, 'record_id', None)
    return ident
