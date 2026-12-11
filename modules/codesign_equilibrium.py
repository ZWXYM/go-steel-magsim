"""Single-domain (macrospin) global-minimum equilibrium of one grain.

For a grain orientation and an applied field H along a sample direction d, the
solver finds the global minimum over unit vectors m of the energy density

    e(m) = K1 (g1^2 g2^2 + g2^2 g3^2 + g3^2 g1^2)
           - mu0 Ms H (m . d)
           + 0.5 mu0 Ms^2 sum_k N_k m_k^2            (sample frame)

with g = R m the direction cosines on the crystal <100> axes (rows of R are
the crystal axes written in the sample frame). Exchange vanishes for the
uniform state of the 16 x 16 x 1 nm MuMax3 cell. The search is a dense
+/- symmetric sphere grid, then heavy-ball projected gradient descent from
the grid optimum, the six crystal axes and the field direction.

This is the solver used to build the grain-response library of the
co-design platform. torch (GPU or CPU) is used when it is installed; the
NumPy path gives the same algorithm for small libraries and tests.
"""
import math

import numpy as np

MU0 = 4e-7 * math.pi
MS = 1.56e6  # A/m; mu0*Ms = 1.960 T, the saturation cap adopted for the thesis curves
H_NODES = np.array([0.0, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 50.0, 100.0, 200.0,
                    500.0, 800.0, 1000.0, 1500.0, 2000.0, 3000.0, 5000.0, 7500.0, 10000.0,
                    15000.0, 20000.0, 30000.0, 40000.0, 50000.0])


def prism_demag(a, b, c):
    """Aharoni (1998) demagnetizing factors (Nx, Ny, Nz) of a 2a x 2b x 2c prism."""
    def f(a, b, c):
        r = math.sqrt(a * a + b * b + c * c)
        ab, bc, ac = math.hypot(a, b), math.hypot(b, c), math.hypot(a, c)
        t = ((b * b - c * c) / (2 * b * c) * math.log((r - a) / (r + a))
             + (a * a - c * c) / (2 * a * c) * math.log((r - b) / (r + b))
             + b / (2 * c) * math.log((ab + a) / (ab - a))
             + a / (2 * c) * math.log((ab + b) / (ab - b))
             + c / (2 * a) * math.log((bc - b) / (bc + b))
             + c / (2 * b) * math.log((ac - a) / (ac + a))
             + 2 * math.atan(a * b / (c * r))
             + (a ** 3 + b ** 3 - 2 * c ** 3) / (3 * a * b * c)
             + (a * a + b * b - 2 * c * c) / (3 * a * b * c) * r
             + c / (a * b) * (math.hypot(a, c) + math.hypot(b, c))
             - (ab ** 3 + bc ** 3 + ac ** 3) / (3 * a * b * c))
        return t / math.pi
    return np.array([f(b, c, a), f(c, a, b), f(a, b, c)])


N_DEMAG = prism_demag(8.0, 8.0, 0.5)  # 16 x 16 x 1 nm cell


def fibonacci_sphere(n):
    i = np.arange(n) + 0.5
    phi = np.arccos(1 - 2 * i / n)
    theta = math.pi * (1 + 5 ** 0.5) * i
    return np.stack([np.cos(theta) * np.sin(phi), np.sin(theta) * np.sin(phi), np.cos(phi)], 1)


def backend():
    try:
        import torch
        return 'torch-cuda' if torch.cuda.is_available() else 'torch-cpu'
    except ImportError:
        return 'numpy'


def equilibrium_J(R, K1, directions, H=H_NODES, n_grid=2000, n_iter=500, chunk=2000,
                  demag=N_DEMAG, use_torch=None):
    """Return J[n_grain, n_dir, n_H] in tesla (mu0 Ms m.d at the global minimum).

    R: (N, 3, 3) rows are crystal axes in the sample frame.
    K1: scalar or (N,) in J/m^3.  directions: (D, 3) unit vectors in the sample frame.
    """
    if use_torch is None:
        use_torch = backend() != 'numpy'
    if use_torch:
        import torch
        xp = torch
        dev = torch.device('cuda' if torch.cuda.is_available() else 'cpu')

        def arr(a):
            return torch.as_tensor(np.asarray(a, dtype=float), dtype=torch.float64, device=dev)

        def expand(a, shape):
            return a.expand(*shape)

        def keep_sum(a):
            return a.sum(1, keepdim=True)

        def tonp(a):
            return a.cpu().numpy()

        def index(n):
            return torch.arange(n, device=dev)
    else:
        xp = np

        def arr(a):
            return np.asarray(a, dtype=float)

        def expand(a, shape):
            return np.broadcast_to(a, shape)

        def keep_sum(a):
            return a.sum(1, keepdims=True)

        def tonp(a):
            return np.asarray(a)

        def index(n):
            return np.arange(n)
    R = np.asarray(R, dtype=float)
    N = R.shape[0]
    K1 = np.broadcast_to(np.asarray(K1, dtype=float), (N,)).copy()
    H = np.asarray(H, dtype=float)
    D = np.asarray(directions, dtype=float)
    half = fibonacci_sphere(n_grid // 2)
    grid = arr(np.concatenate([half, -half]))  # +/- symmetric
    Nd = arr(demag)
    scale = MU0 * MS * MS  # energies in units of mu0 Ms^2
    nH = len(H)
    hs = arr(H / MS)
    out = np.zeros((N, len(D), nH))
    for s in range(0, N, chunk):
        Rc = arr(R[s:s + chunk])
        Kc = arr(K1[s:s + chunk] / scale)
        n = Rc.shape[0]
        g = xp.einsum('nij,mj->nmi', Rc, grid)
        g2 = g * g
        ecub = Kc[:, None] * (g2[..., 0] * g2[..., 1] + g2[..., 1] * g2[..., 2] + g2[..., 2] * g2[..., 0])
        edem = 0.5 * ((grid * grid) @ Nd)
        for di in range(len(D)):
            d = arr(D[di])
            proj = grid @ d
            m0 = []
            for hi in range(nH):
                # tiny tie-break toward +d so that the degenerate H=0 state is the + branch
                e = ecub + edem[None, :] - (float(H[hi]) / MS + 1e-12) * proj[None, :]
                m0.append(grid[xp.argmin(e, 1)])
            m0 = xp.stack(m0, 1)  # (n, nH, 3)
            starts = [m0]
            for ax in range(3):
                a = expand(Rc[:, ax][:, None, :], (n, nH, 3))
                starts += [a, -a]
            starts.append(expand(d[None, None, :], (n, nH, 3)))
            S = len(starts)
            m = xp.stack(starts, 2).reshape(-1, 3) * 1.0
            Rr = expand(Rc[:, None, None], (n, nH, S, 3, 3)).reshape(-1, 3, 3)
            Kr = expand(Kc[:, None, None], (n, nH, S)).reshape(-1)
            hr = expand(hs[None, :, None], (n, nH, S)).reshape(-1)
            eta, mom = 0.5, 0.9  # heavy-ball projected gradient descent
            v = m * 0.0
            for _ in range(n_iter):
                gg = xp.einsum('bij,bj->bi', Rr, m)
                gq = gg * gg
                dg = 2 * Kr[:, None] * gg * (keep_sum(gq) - gq)
                grad = xp.einsum('bji,bj->bi', Rr, dg) + Nd[None, :] * m - hr[:, None] * d[None, :]
                grad = grad - keep_sum(grad * m) * m
                v = mom * v - eta * grad
                v = v - keep_sum(v * m) * m
                m = m + v
                m = m / xp.sqrt(keep_sum(m * m))
            gg = xp.einsum('bij,bj->bi', Rr, m)
            gq = gg * gg
            E = (Kr * (gq[:, 0] * gq[:, 1] + gq[:, 1] * gq[:, 2] + gq[:, 2] * gq[:, 0])
                 + 0.5 * ((m * m) @ Nd) - (hr + 1e-12) * (m @ d))
            best = xp.argmin(E.reshape(n * nH, S), 1)
            mm = m.reshape(n * nH, S, 3)[index(n * nH), best]
            out[s:s + n, di] = tonp(MU0 * MS * (mm.reshape(n, nH, 3) @ d))
    return out
