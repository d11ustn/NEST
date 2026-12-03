# Natrix2 Unit Test

Unit tests for Natrix2 on branch `dev` as of 2026-12-02, generated with `config_presets/illumina_testrun.yaml`. Each test runs a single pipeline rule on fixed input data and compares the output with a stored reference.

## Setup

Copy the `.tests/` folder into the Natrix2 main folder next to the `Snakefile`, since all test paths are defined relative to this location. Then activate the Natrix2 conda environment and make sure pytest is installed before running the tests from the Natrix2 main folder.

## Run

```shell
# Run all tests from the Natrix2 main folder
pytest -v .tests/unit/
```

```shell
# Run the test for a single rule, for example cdhit
pytest -v .tests/unit/test_cdhit.py
```

All tests are expected to pass.

## Reference database

The PR2 reference database used by mothur for taxonomic classification is not included, so `test_mothur_classify` is skipped without it. To include this test, first run the Illumina test run with `pipeline.sh`, which downloads the database automatically.