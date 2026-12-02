"""Decision rules fitted exclusively on already matured observations."""
import numpy as np
from sklearn.linear_model import LogisticRegression

GATE_RATIO = .99
MIN_REVIEW = 28
REVIEW_SIZE = 252


def recent_matured(history, anchor, horizon, limit=REVIEW_SIZE):
    return history[history + horizon < anchor][-limit:]


def price_gate(calibration, forecasts, y, recent):
    active = []
    states = {}
    for code in forecasts:
        if code == 'M00':
            continue
        loss = calibration.get(code)
        if loss is None:
            states[code] = 'coverage_insufficient'
        elif loss >= calibration['M00'] * GATE_RATIO:
            states[code] = 'initial_rejected'
        elif len(recent) >= MIN_REVIEW:
            candidate = forecasts[code][recent]
            ours = np.mean(abs(candidate - y[recent]))
            baseline = np.mean(abs(y[recent]))
            if not np.isfinite(ours) or ours >= baseline * GATE_RATIO:
                states[code] = 'retired_on_matured_results'
            else:
                active.append(code)
                states[code] = 'active'
        else:
            active.append(code)
            states[code] = 'active'
    if not active:
        return {'M00': 1.}, states
    inverse = {code: 1 / max(calibration[code], 1e-8) for code in active}
    weights = {'M00': .35, **{key: .65 * value / sum(inverse.values()) for key, value in inverse.items()}}
    return weights, states


def probability_gate(y, raw, bases, history, horizon, current_raw, current_baseline):
    baseline = np.full(len(current_raw), current_baseline)
    history = history[np.isfinite(raw[history]) & np.isfinite(bases[history])]
    validation = history[-max(MIN_REVIEW, len(history) // 3):]
    fit = recent_matured(history, validation[0], horizon) if len(validation) else history
    evidence = {'fit_n': len(fit), 'validation_n': len(validation)}
    if len(fit) < MIN_REVIEW or len(validation) < MIN_REVIEW or np.unique(y[fit] > 0).size < 2 or raw[fit].std() <= .001:
        return baseline, {'status': 'coverage_insufficient', **evidence}

    def logit(probabilities):
        values = np.clip(probabilities, .01, .99)
        return np.log(values / (1 - values)).reshape(-1, 1)

    model = LogisticRegression(C=.5).fit(logit(raw[fit]), y[fit] > 0)
    candidate = model.predict_proba(logit(raw[validation]))[:, 1]
    actual = y[validation] > 0
    model_brier = float(np.mean((candidate - actual) ** 2))
    baseline_brier = float(np.mean((bases[validation] - actual) ** 2))
    evidence.update(candidate_brier=model_brier, baseline_brier=baseline_brier)
    if model_brier >= baseline_brier * GATE_RATIO:
        return baseline, {'status': 'degraded_to_base_rate', **evidence}
    return model.predict_proba(logit(current_raw))[:, 1], {'status': 'active', **evidence}


def interval_bounds(y, predictions, scale, known, points, current_scale):
    residuals = (y[known] - predictions[known]) / scale[known]
    quantiles = np.quantile(residuals[np.isfinite(residuals)], [.1, .9])
    return points + quantiles[0] * current_scale, points + quantiles[1] * current_scale
