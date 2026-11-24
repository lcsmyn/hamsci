"""Reflection-height error budget for WWV (Fort Collins) -> Bay Area, Point Arguello prior.

Model: plasma-frequency profile = Chapman E (day) + optional F1 ledge + Chapman F2.
No magnetic field (O/X splitting ignored), Martyn's theorem with curved-earth angle.
"""
import numpy as np
from scipy.integrate import quad
from scipy.optimize import brentq, least_squares

R = 6371.0
rng = np.random.default_rng(1)

def gc(lat1, lon1, lat2, lon2):
    p1, l1, p2, l2 = map(np.radians, (lat1, lon1, lat2, lon2))
    d = np.arccos(np.sin(p1)*np.sin(p2) + np.cos(p1)*np.cos(p2)*np.cos(l2-l1))
    return R*d

def midpoint(lat1, lon1, lat2, lon2):
    p1, l1, p2, l2 = map(np.radians, (lat1, lon1, lat2, lon2))
    bx = np.cos(p2)*np.cos(l2-l1); by = np.cos(p2)*np.sin(l2-l1)
    pm = np.arctan2(np.sin(p1)+np.sin(p2), np.hypot(np.cos(p1)+bx, by))
    lm = l1 + np.arctan2(by, np.cos(p1)+bx)
    return np.degrees(pm), np.degrees(lm)

WWV = (40.68, -105.04); RX = (37.6, -122.1); PA = (34.8, -120.5)
D = gc(*WWV, *RX); M = midpoint(*WWV, *RX); dPA = gc(*PA, *M)
print(f"WWV->RX {D:.0f} km, midpoint {M[0]:.1f}N {-M[1]:.1f}W, PA->midpoint {dPA:.0f} km, "
      f"LT offset {(M[1]-PA[1])*4:.0f} min")
phi = D/2/R  # half central angle

def chap(h, fo, hm, H):
    z = (h-hm)/H
    return fo**2*np.exp(1-z-np.exp(-z))  # fp^2, alpha-Chapman

def fp2(h, p):
    v = chap(h, p['foF2'], p['hmF2'], p['H'])
    if p.get('foE', 0) > 0: v = v + chap(h, p['foE'], 110., 10.)
    if p.get('foF1', 0) > 0: v = v + chap(h, p['foF1'], 190., 30.)
    return v

def hr_true(fv, p):
    hs = np.linspace(60, p['hmF2'], 4000)
    v = fp2(hs, p) - fv**2
    i = np.argmax(v > 0)
    if v[i] <= 0 or i == 0: return np.nan
    return brentq(lambda h: fp2(h, p)-fv**2, hs[i-1], hs[i])

def hv_vert(fv, p):
    hr = hr_true(fv, p)
    if np.isnan(hr): return np.nan, np.nan
    g = lambda s: 2*s/np.sqrt(max(1-fp2(hr-s*s, p)/fv**2, 1e-12))
    val, _ = quad(g, 0, np.sqrt(hr-60), limit=200)
    return 60+val, hr

def cos_inc(hv):
    p = np.sqrt(R**2 + (R+hv)**2 - 2*R*(R+hv)*np.cos(phi))
    return np.sqrt(1 - (R*np.sin(phi)/p)**2)

def oblique(f, p):
    """returns oblique virtual height and true reflection height (Martyn, iterate)"""
    hv = 250.
    for _ in range(30):
        fv = f*cos_inc(hv)
        hv_new, hr = hv_vert(fv, p)
        if np.isnan(hv_new): return np.nan, np.nan
        if abs(hv_new-hv) < 0.01: break
        hv = 0.5*hv + 0.5*hv_new
    return hv, hr

SCEN = {
  'day':   dict(bands=(10., 15.), p=dict(foF2=8.0, hmF2=250., H=45., foE=3.0, foF1=0.0)),
  'night': dict(bands=(5., 10.),  p=dict(foF2=5.5, hmF2=300., H=55., foE=0.0, foF1=0.0)),
}
# midpoint truth vs Point Arguello: assumed 1-sigma differences (spatial ~ 900 km + autoscaling)
SIG = dict(foF2=0.12, hmF2=20., H=0.20, foE=0.05)

def draw(p0, scale=1.0, f1=False):
    p = dict(p0)
    p['foF2'] *= 1+scale*SIG['foF2']*rng.standard_normal()
    p['hmF2'] += scale*SIG['hmF2']*rng.standard_normal()
    p['H'] *= 1+scale*SIG['H']*rng.standard_normal()
    if p0['foE'] > 0: p['foE'] *= 1+scale*SIG['foE']*rng.standard_normal()
    if f1: p['foF1'] = 4.0 + 0.5*rng.standard_normal()
    return p

def fit(p_prior, bands, hobs, sig_h, absolute=True):
    keys = ['foF2', 'hmF2', 'H']
    x0 = np.array([p_prior[k] for k in keys])
    def res(x):
        p = dict(p_prior); p.update(zip(keys, x))
        hv = np.array([oblique(f, p)[0] for f in bands])
        if np.any(np.isnan(hv)): return np.full((len(bands) if absolute else 1)+3, 1e3)
        r = (hv-hobs)/sig_h if absolute else [((hv[1]-hv[0])-(hobs[1]-hobs[0]))/(sig_h*np.sqrt(2))]
        pr = [(x[0]/x0[0]-1)/SIG['foF2'], (x[1]-x0[1])/SIG['hmF2'], (x[2]/x0[2]-1)/SIG['H']]
        return np.concatenate([np.atleast_1d(r), pr])
    lb, ub = np.array([1.0, 150., 15.]), np.array([20., 450., 150.])
    sol = least_squares(res, np.clip(x0, lb+1e-6, ub-1e-6), diff_step=1e-3, bounds=(lb, ub))
    p = dict(p_prior); p.update(zip(keys, sol.x)); return p

def run(name, N=150, sig_h=3.0, f1_truth=False):
    sc = SCEN[name]; b = sc['bands']
    out = {k: [] for k in ('A_h1', 'A_dh', 'B_h1', 'B_dh', 'C_h1', 'C_dh')}
    truth0 = [oblique(f, sc['p']) for f in b]
    n = 0
    while n < N:
        tr = draw(sc['p'], f1=f1_truth)       # truth at midpoint
        prior = draw(tr)                      # what PA tells you (differs by SIG)
        prior['foF1'] = 0.0
        if f1_truth and name == 'day': pass
        T = [oblique(f, tr) for f in b]
        P = [oblique(f, prior) for f in b]
        if np.any(np.isnan(np.array(T+P))): continue
        hr_t = np.array([t[1] for t in T]); hv_t = np.array([t[0] for t in T])
        hobs = hv_t + sig_h*rng.standard_normal(2)
        # A: PA profile only
        hr_A = np.array([q[1] for q in P])
        # B: fit own absolute virtual heights; C: only the difference of virtual heights
        res = {}
        for tag, ab in (('B', True), ('C', False)):
            pf = fit(prior, b, hobs, sig_h, ab)
            Q = [oblique(f, pf) for f in b]
            res[tag] = np.array([q[1] for q in Q])
        for tag, hr in (('A', hr_A), ('B', res['B']), ('C', res['C'])):
            out[f'{tag}_h1'].append(hr[0]-hr_t[0]); out[f'{tag}_dh'].append((hr[1]-hr[0])-(hr_t[1]-hr_t[0]))
        n += 1
    print(f"\n[{name}{' +F1 in truth' if f1_truth else ''}] bands {b} MHz; nominal: "
          + ", ".join(f"{f:g} MHz h'={t[0]:.0f} hr={t[1]:.0f} km" for f, t in zip(b, truth0))
          + f"; true dh={truth0[1][1]-truth0[0][1]:.0f} km")
    for tag, lab in (('A', 'PA profile only'), ('B', "fit own abs h' (+-%.0f km)" % sig_h), ('C', "fit own h' difference only")):
        e1 = np.array(out[f'{tag}_h1']); ed = np.array(out[f'{tag}_dh'])
        print(f"  {lab:32s} hr err: bias {e1.mean():+5.1f} rms {e1.std():5.1f} km | dh err: bias {ed.mean():+5.1f} rms {ed.std():5.1f} km")

for nm in ('day', 'night'):
    run(nm)
run('day', f1_truth=True)
