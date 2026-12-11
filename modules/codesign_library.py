"""Grain-response library and texture integration (material magnetics module).

The library is a fixed set of orientations:
  * U: uniform random orientations on SO(3)              (background component)
  * G: uniform orientations inside a 35 deg ball around ideal Goss (Goss component)
For RD and TD and the 26 physical field nodes each entry stores
  * J_rot: macrospin equilibrium polarization of the MuMax3 cell (rotation process,
           thin-cell demagnetization included), for two K1 values;
  * J_dw:  domain-phase limit, the largest projection on the field direction that a
           mixture of easy-axis domains with zero net normal component can reach
           (ideal wall motion in a sheet).
Grain response J = max(J_dw, J_rot(H)).

A texture (q, theta0, s, Si) is integrated with self-normalised importance weights
over the fixed library, so a new texture needs no new micromagnetic solve or random
sampling. The direction feature of a texture is the mean polarization over
100-3000 A/m along RD and TD; it is the micromagnetic input of the correlation model.
"""
import hashlib
import itertools
import math
from pathlib import Path

import numpy as np

from modules.codesign_equilibrium import H_NODES, MS, MU0, equilibrium_J

DIRS = ('RD', 'TD')
DIR_VECTORS = np.array([[1.0, 0, 0], [0, 1.0, 0]])
ND = np.array([0, 0, 1.0])
GOSS = np.array([[0, 1 / math.sqrt(2), 1 / math.sqrt(2)],
                 [0, -1 / math.sqrt(2), 1 / math.sqrt(2)],
                 [1.0, 0, 0]])  # rows: crystal axes in the sample frame
K1_LIB = (35600.0, 36000.0)
BALL_DEG = 35.0
FEATURE_BAND = (100.0, 3000.0)
LIBRARY_KEYS = ('R', 'kind', 'J_rot', 'J_dw', 'H', 'K1', 'seed', 'ball_deg')


def k1_of_si(si):
    """Linear K1(Si) used for the library interpolation, J/m^3."""
    return 48000.0 - 4000.0 * float(si)


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def axis_angle(axis, ang):
    axis = axis / np.linalg.norm(axis, axis=-1, keepdims=True)
    x, y, z = axis[..., 0], axis[..., 1], axis[..., 2]
    c, s, C = np.cos(ang), np.sin(ang), 1 - np.cos(ang)
    return np.stack([np.stack([c + x * x * C, x * y * C - z * s, x * z * C + y * s], -1),
                     np.stack([y * x * C + z * s, c + y * y * C, y * z * C - x * s], -1),
                     np.stack([z * x * C - y * s, z * y * C + x * s, c + z * z * C], -1)], -2)


def random_rotations(n, rng):
    """Shoemake uniform rotations as sample-frame rotation matrices."""
    u1, u2, u3 = rng.random((3, n))
    q = np.stack([np.sqrt(1 - u1) * np.sin(2 * np.pi * u2), np.sqrt(1 - u1) * np.cos(2 * np.pi * u2),
                  np.sqrt(u1) * np.sin(2 * np.pi * u3), np.sqrt(u1) * np.cos(2 * np.pi * u3)], 1)
    x, y, z, w = q.T
    return np.stack([np.stack([1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)], -1),
                     np.stack([2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)], -1),
                     np.stack([2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)], -1)], 1)


def ball_rotations(n, max_deg, rng):
    """Haar-uniform rotations with angle <= max_deg (angle pdf ~ 1 - cos w)."""
    wmax = math.radians(max_deg)
    grid = np.linspace(0, wmax, 20001)
    cdf = grid - np.sin(grid)
    w = np.interp(rng.random(n) * cdf[-1], cdf, grid)
    return axis_angle(rng.normal(size=(n, 3)), w)


def cubic_group():
    mats = []
    for p in itertools.permutations(range(3)):
        for s in itertools.product([1, -1], repeat=3):
            M = np.zeros((3, 3))
            for i in range(3):
                M[i, p[i]] = s[i]
            if np.linalg.det(M) > 0:
                mats.append(M)
    return np.array(mats)


CUBIC = cubic_group()


def disorientation_deg(rows, centre_rows):
    """Smallest rotation angle (deg) between orientations and one centre, over cubic symmetry."""
    A = np.swapaxes(rows, -1, -2)
    M = np.einsum('ij,njk->nik', centre_rows, A)
    tr = np.einsum('sij,nji->ns', CUBIC, M)
    return np.degrees(np.arccos(np.clip((tr.max(1) - 1) / 2, -1, 1)))


def domain_phase_limit(rows, d, n=ND):
    """Largest m.d over mixtures of the six easy axes with zero net m.n."""
    axes = np.concatenate([rows, -rows], 1)
    t = axes @ d
    p = axes @ n
    best = np.where(np.abs(p) < 1e-9, t, -np.inf).max(1)
    ti, tj = t[:, :, None], t[:, None, :]
    pi, pj = p[:, :, None], p[:, None, :]
    ok = pi * pj < 0
    val = np.where(ok, (pj * ti - pi * tj) / np.where(ok, pj - pi, 1), -np.inf)
    return np.maximum(best, val.reshape(len(t), -1).max(1))


def build_library(path, n_uniform=20000, n_ball=40000, seed=20261208, n_iter=500, n_grid=2000,
                  progress=None, use_torch=None):
    """Compute and write a library .npz. The thesis library used the defaults (GPU, ~16 min)."""
    rng = np.random.default_rng(seed)
    U = np.swapaxes(random_rotations(n_uniform, rng) @ GOSS.T, -1, -2)
    B = ball_rotations(n_ball, BALL_DEG, rng)
    G = np.einsum('nij,kj->nki', B, GOSS)
    R = np.concatenate([U, G], 0)
    kind = np.r_[np.zeros(n_uniform, int), np.ones(n_ball, int)]
    J_rot = []
    for i, k1 in enumerate(K1_LIB):
        if progress:
            progress(f'K1={k1:g} J/m3 ({i + 1}/{len(K1_LIB)})')
        J_rot.append(equilibrium_J(R, k1, DIR_VECTORS, n_iter=n_iter, n_grid=n_grid, use_torch=use_torch))
    J_rot = np.stack(J_rot, 0)
    J_dw = MU0 * MS * np.stack([domain_phase_limit(R, d) for d in DIR_VECTORS], 1)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'xb') as stream:
        np.savez_compressed(stream, R=R, kind=kind, J_rot=J_rot, J_dw=J_dw, H=H_NODES,
                            K1=np.array(K1_LIB), seed=seed, ball_deg=BALL_DEG)
    return path


class GrainLibrary:
    """Read-only view of one library file, identified by its SHA-256."""

    def __init__(self, path):
        self.path = Path(path).resolve()
        if not self.path.is_file():
            raise FileNotFoundError('晶粒响应库文件不存在：' + str(self.path))
        self.sha256 = file_sha256(self.path)
        with np.load(self.path) as data:
            missing = [k for k in LIBRARY_KEYS if k not in data.files]
            if missing:
                raise ValueError('晶粒响应库缺少字段：' + ','.join(missing))
            lib = {k: np.array(data[k]) for k in LIBRARY_KEYS}
        n = lib['R'].shape[0]
        if (lib['R'].shape != (n, 3, 3) or lib['kind'].shape != (n,) or lib['J_dw'].shape != (n, 2)
                or lib['J_rot'].shape != (2, n, 2, len(lib['H'])) or lib['K1'].shape != (2,)):
            raise ValueError('晶粒响应库数组形状不符')
        if not np.allclose(lib['H'], H_NODES):
            raise ValueError('晶粒响应库的物理场强节点与平台不符')
        self.H = lib['H']
        self.R, self.kind, self.K1 = lib['R'], lib['kind'], lib['K1']
        self.J_rot, self.J_dw = lib['J_rot'], lib['J_dw']
        self.J_grain = np.maximum(self.J_dw[None, :, :, None], self.J_rot)
        self.goss_index = np.where(self.kind == 1)[0]
        self.background = self.kind == 0
        self.seed, self.ball_deg = int(lib['seed']), float(lib['ball_deg'])

    def info(self):
        return dict(file=self.path.name, sha256=self.sha256, n_orientations=int(len(self.kind)),
                    n_background=int(self.background.sum()), n_goss_ball=int(len(self.goss_index)),
                    K1_J_per_m3=self.K1.tolist(), ball_deg=self.ball_deg, seed=self.seed,
                    H_A_per_m=self.H.tolist(), saturation_polarization_T=MU0 * MS)

    def integrate(self, q, theta0_deg, s_deg, si, mode='grain'):
        """Texture-integrated B_RD(H), B_TD(H) in tesla on the 26 nodes and the Goss ESS."""
        q, theta0_deg, s_deg, si = (float(v) for v in (q, theta0_deg, s_deg, si))
        if not (0 <= q <= 1 and 0 < s_deg <= 60 and 0 <= theta0_deg <= 45 and 0 < si < 7):
            raise ValueError('织构参数超出可积分范围')
        if mode not in ('grain', 'rot', 'dw'):
            raise ValueError('未知响应模式')
        k = float(np.clip((k1_of_si(si) - self.K1[0]) / (self.K1[1] - self.K1[0]), 0, 1))
        if mode == 'dw':
            J = np.broadcast_to(self.J_dw[:, :, None], self.J_rot.shape[1:])
        else:
            base = self.J_grain if mode == 'grain' else self.J_rot
            J = (1 - k) * base[0] + k * base[1]
        centre = np.einsum('ij,kj->ki', axis_angle(np.array([0, 0, 1.0]), math.radians(theta0_deg)), GOSS)
        w = np.exp(-0.5 * (disorientation_deg(self.R[self.goss_index], centre) / s_deg) ** 2)
        if not w.sum() > 0:
            raise ValueError('该织构在 Goss 球内没有有效权重')
        J_goss = (w[:, None, None] * J[self.goss_index]).sum(0) / w.sum()
        J_bg = J[self.background].mean(0)
        B = q * J_goss + (1 - q) * J_bg + MU0 * self.H[None, :]
        return B, dict(ess_goss=float(w.sum() ** 2 / (w * w).sum()), K1_J_per_m3=k1_of_si(si))

    def feature(self, B):
        """Direction features (T): mean J over 100-3000 A/m for RD and TD."""
        act = (self.H >= FEATURE_BAND[0]) & (self.H <= FEATURE_BAND[1])
        B = np.asarray(B)
        return (B[..., act] - MU0 * self.H[act]).mean(-1)

    def texture_response(self, q, theta0_deg, s_deg, si):
        B, info = self.integrate(q, theta0_deg, s_deg, si, 'grain')
        B_rot, _ = self.integrate(q, theta0_deg, s_deg, si, 'rot')
        f = self.feature(B)
        return dict(params=dict(q=q, theta0_deg=theta0_deg, s_deg=s_deg, Si_pct=si),
                    H_A_per_m=self.H.tolist(),
                    curves={d: dict(B_grain_T=B[i].tolist(), B_rotation_T=B_rot[i].tolist()) for i, d in enumerate(DIRS)},
                    features_T={d: float(f[i]) for i, d in enumerate(DIRS)},
                    feature_band_A_per_m=list(FEATURE_BAND), library_sha256=self.sha256, **info)
