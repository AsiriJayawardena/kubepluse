# Foundation-model forecasters and the Isolation Forest library (sources, 2026-12-18)

The primary sources behind the `isolation-forest`, `chronos` and `toto` detectors (detector-plugin
skill; ADR-0006 amendment of 2026-12-18). Every claim has a URL and a short verbatim quote. Items
marked **UNVERIFIED** could not be confirmed from a primary source. GitHub was not reachable at
usable speed from the build machine, so repository files (LICENSE, pyproject) were not read; the
PyPI and Hugging Face metadata were.

## Isolation Forest: scikit-learn, not PyOD

| Claim | Source | Quote |
|---|---|---|
| PyOD's latest release needs numba and matplotlib | https://pypi.org/pypi/pyod/json (3.6.10, uploaded 2026-12-17) | `requires_dist`: `'joblib>=1.5', 'matplotlib', 'numpy>=1.19', 'numba>=0.51', 'scipy>=1.5.1', 'scikit-learn>=0.22.0'` |
| PyOD's licence | same | `license_expression`: `BSD-2-Clause` |
| scikit-learn's version, licence and dependencies | https://pypi.org/pypi/scikit-learn/json (1.10.0, 2026-12-09) | `BSD-3-Clause`; `'numpy>=1.26.3', 'scipy>=1.12.0', 'joblib>=1.4.0', 'narwhals>=2.0.1', 'threadpoolctl>=3.5.0'` |

Installed size on Linux x86_64 (sum of the uncompressed cp312 manylinux wheels, measured by
reading the wheels' zip directories, 2026-12-18; bytecode compiled in the image adds to both):

| Set | Packages | Installed |
|---|---|---|
| scikit-learn path (chosen) | scikit-learn 1.10.0 (32.9 MiB), joblib 1.6.0, cloudpickle 3.1.3, threadpoolctl 3.8.0 | 33.9 MiB |
| PyOD on top of that | pyod 3.6.10, numba 0.68.1, llvmlite 0.50.0 (171.0 MiB), matplotlib 3.11.2, contourpy, cycler, fonttools, kiwisolver, pillow, pyparsing | +265.1 MiB |

PyOD's `IForest` wraps scikit-learn's `IsolationForest`, so the detector uses that class directly.
scipy and narwhals were already in core's lock (statsmodels).

## Chronos (amazon-science)

| Claim | Source | Quote |
|---|---|---|
| The inference package and its licence | https://pypi.org/pypi/chronos-forecasting/json (3.0.0, 2026-12-04) | `license`: `Apache License Version 2.0, January 2004`; `requires_dist`: `'torch<3,>=2.7', 'transformers<6,>=5.0'`, `'numpy<3,>=2.0'`, `'pandas<4,>=2.2.2'` |
| Install method | https://huggingface.co/amazon/chronos-bolt-small (README at revision a910a04544e1) | "pip install chronos-forecasting" |
| What Chronos-Bolt is | same | "Chronos-Bolt is a family of pretrained time series forecasting models which can be used for zero-shot forecasting." |
| Sizes of the variants | same | "chronos-bolt-tiny ... 9M", "chronos-bolt-mini ... 21M", "chronos-bolt-small ... 48M", "chronos-bolt-base ... 205M" |
| CPU inference | same | `device_map="cuda",  # use "cpu" for CPU inference and "mps" for Apple Silicon` |
| Licence of the weights | same | "This project is licensed under the Apache-2.0 License." (and `license: apache-2.0` in the card metadata) |
| Quantile output | same | "Chronos-Bolt models generate quantile forecasts, so forecast has shape [num_series, num_quantiles, prediction_length]." |
| Missing values | `chronos/base.py` in the 3.0.0 wheel | "use left-padding with ``torch.nan`` to align series of different lengths"; `chronos_bolt.py` builds its mask with `torch.isnan(context).logical_not()` |
| A newer family exists | same README | "Update Dec 6, 2026: We released Chronos-3 ... We recommend upgrading." Not pinned or evaluated here |

Pinned revisions (Hugging Face API `https://huggingface.co/api/models/<repo>?blobs=true`, 2026-12-18;
the safetensors sha256 is the LFS hash the API reports; config.json was hashed after download):

| Name (`kubepulse models fetch`) | Repo @ revision | Parameters | model.safetensors |
|---|---|---|---|
| `chronos-bolt-tiny` | `amazon/chronos-bolt-tiny@b2a474ce261ca45f27a2113e01fc731cf34f9095` | 8,652,672 | 34,622,352 B, sha256 `75068728…030a32` |
| `chronos-bolt-small` | `amazon/chronos-bolt-small@a910a04544e1ca518777f0ebc30f0ca2a0ea08bb` | 47,718,016 | 190,888,824 B, sha256 `06a6a19b…8a21dd` |

## Toto (Datadog)

| Claim | Source | Quote |
|---|---|---|
| Install method | https://huggingface.co/Datadog/Toto-Open-Base-1.0 (README at revision 0411ceb27bdf) | "pip install toto-ts" |
| Size | same | "Toto-Open-Base-1.0 ... 151M ... 605 MB"; the API reports 151,306,080 F32 parameters |
| Licence of the weights | same (card metadata) | `license: apache-2.0` |
| Inference API | same | `toto = Toto.from_pretrained('Datadog/Toto-Open-Base-1.0').to(DEVICE)`, `forecaster = TotoForecaster(toto.model)`, `MaskedTimeseries(series=..., padding_mask=..., id_mask=..., timestamp_seconds=..., time_interval_seconds=...)`, `forecast.quantile(0.1)` |
| Point forecast | same | "we take the **median** across 256 samples to produce a point forecast" |
| Code licence | https://pypi.org/pypi/toto-ts/json (0.2.0, 2026-02-26) | `license_expression`: `Apache-2.0` |
| It cannot share core's environment | same | `requires_dist`: `'torch==2.7.0'`, `'numpy==1.26.4'`, `'pandas==2.2.3'`, `'scikit-learn==1.5.0'`, `'transformers==4.52.1'`, `'mypy==1.11.1'`, `'pytest==8.3.5'` (all hard requirements) |
| Its inference path needs gluonts, which needs pandas < 3 | the 0.2.0 wheel (`toto/inference/forecaster.py`: `from gluonts.torch.distributions import AffineTransformed`); https://pypi.org/pypi/gluonts/json (0.17.0) | `'pandas<3,>=1.4'` |
| CPU inference | **UNVERIFIED**: the card's example uses `DEVICE = 'cuda'` and does not mention CPU | |

Pinned revision: `toto-open-base-1.0` = `Datadog/Toto-Open-Base-1.0@0411ceb27bdf7fc3e4892e99edc8ad08192dc3c5`,
model.safetensors 605,239,264 B, sha256 `69b67e60…22fa4c`.

**Consequence.** core pins numpy 2.5.5, pandas 3.1.2 and scikit-learn 1.10.0, so `toto-ts` cannot be
in core's lock or its `foundation` extra. The `toto` detector and its backend are built against the
card's API but have not run (UNVERIFIED). A separate environment would need `toto-ts` installed
without its pins plus gluonts with pandas 3, which neither project supports today. Revisit when
toto-ts relaxes its pins.

## Measured cost

See the detector-plugin skill, "Cost as measured".
