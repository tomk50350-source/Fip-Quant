"""Optional CPU-only model candidates. Missing wheels keep the core pipeline usable."""
from importlib.util import find_spec

import numpy as np

CANDIDATES = {'M05-LGB': ('lightgbm', 'LightGBM'), 'M05-CB': ('catboost', 'CatBoost')}


def available_candidates():
    return {code: name for code, (module, name) in CANDIDATES.items() if find_spec(module) is not None}


def candidate_model(code):
    if code == 'M05-LGB':
        from lightgbm import LGBMRegressor
        return LGBMRegressor(n_estimators=60, num_leaves=9, max_depth=4, learning_rate=.04,
                             min_child_samples=35, reg_lambda=2, verbosity=-1, n_jobs=1, random_state=18)
    from catboost import CatBoostRegressor
    return CatBoostRegressor(iterations=60, depth=4, learning_rate=.05, l2_leaf_reg=4,
                             verbose=False, allow_writing_files=False, thread_count=1, random_seed=18)


def candidate_predictions(code, matrix, actual, train, indices, dates, peer):
    train_x, train_y = matrix[train], actual[train]
    if peer is not None:
        px, py, matured = peer
        known = matured < dates[indices[0]]
        if np.count_nonzero(known) >= 120:
            train_x = np.concatenate([train_x, px[known]])
            train_y = np.concatenate([train_y, py[known]])
    # Peer weights are capped so target-stock observations remain influential.
    weights = np.ones(len(train_x))
    if len(train_x) > len(train):
        weights[len(train):] = min(1, len(train) / (len(train_x) - len(train)))
    try:
        model = candidate_model(code)
        model.fit(train_x, train_y, sample_weight=weights)
        values = np.asarray(model.predict(matrix[indices]), dtype=float)
        return np.where(np.isfinite(values), values, np.nan)
    except (ImportError, OSError, ValueError, RuntimeError):
        return np.full(len(indices), np.nan)


def garch_volatility(log_prices, indices, horizon):
    """Fit at the first anchor; feed only returns observed by each later anchor."""
    from arch import arch_model

    first = int(indices[0])
    returns = np.diff(log_prices, prepend=log_prices[0]) * 100
    if first < 150:
        return np.full(len(indices), np.nan)
    sample = returns[max(1, first-503):first+1]
    fitted = arch_model(sample, p=1, q=1, dist='normal', rescale=False).fit(disp='off', show_warning=False)
    if fitted.convergence_flag:
        return np.full(len(indices), np.nan)
    mu, omega, alpha, beta = (fitted.params[name] for name in ('mu', 'omega', 'alpha[1]', 'beta[1]'))
    variance = float(np.asarray(fitted.forecast(horizon=1).variance)[-1, 0])
    next_variance = {}
    for anchor in range(first, int(indices[-1])+1):
        if anchor > first:
            variance = omega + alpha * (returns[anchor]-mu)**2 + beta*variance
        v = variance
        total = v
        for _ in range(1, horizon):
            v = omega + (alpha+beta)*v
            total += v
        next_variance[anchor] = max(np.sqrt(total)/100,.003)
    return np.asarray([next_variance[anchor] for anchor in indices])
