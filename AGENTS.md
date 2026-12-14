# Repository instructions

## Project

`ariston` is a Python library for controlling Ariston devices through cloud polling. It supports Python 3.11 and newer. The package uses `aiohttp` and `requests` and is built with Flit.

## Code map

- `ariston/__init__.py` contains the public helpers, `Ariston` facade, and device selection.
- `ariston/ariston_api.py` handles authentication, cloud requests, retries, and rate limits. It provides synchronous and asynchronous paths.
- `ariston/const.py` defines API fields, endpoint names, device identifiers, and modes. Treat these values as protocol details.
- `ariston/base_device.py`, `ariston/device.py`, and `ariston/velis_base_device.py` contain shared device behavior. Other device modules implement family or model behavior.
- `tests/` contains the `unittest` suite.

## Change guidance

- Preserve public names, defaults, and return behavior unless the task requires a compatibility change.
- Keep synchronous and asynchronous behavior aligned where both versions exist. Update and run tests for both paths when a change affects both.
- When adding device support, check the device identifiers and selection logic in `ariston/const.py` and `ariston/__init__.py`. Add tests for device selection and model behavior.
- Keep tests independent of Ariston accounts and live cloud access. Use mocks and fake responses for network behavior. Do not add credentials to the repository.
- Follow the style of nearby code and tests. The project does not configure a linter or formatter, so do not assume one is available.
- `requirements.txt` contains hash-locked dependencies for the Linux x86_64 CI runner. Change it only as part of a deliberate dependency update and keep its hashes valid.

## Verification

The documented unit test command is:

```bash
python -m unittest discover --start-directory tests --verbose
```

CI runs the suite with coverage and requires at least 90% coverage:

```bash
python -m coverage run --source=ariston -m unittest discover --start-directory tests --verbose
python -m coverage report --show-missing --fail-under=90
```

The test workflow uses Python 3.11. The package metadata requires Python 3.11 or newer.

## Releases

The package publish workflow runs when a GitHub release is published. Its release tag must match the version in `pyproject.toml`. Do not create a release or publish the package as part of routine changes.
