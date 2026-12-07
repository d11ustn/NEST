import os
import sys

import subprocess as sp
from tempfile import TemporaryDirectory
import shutil
from pathlib import Path, PurePosixPath

sys.path.insert(0, os.path.dirname(__file__))

import common


def test_mothur_classify():

    with TemporaryDirectory() as tmpdir:
        workdir = Path(tmpdir) / "workdir"
        data_path = PurePosixPath(".tests/unit/mothur_classify/data")
        expected_path = PurePosixPath(".tests/unit/mothur_classify/expected")

        # Copy data to the temporary workdir.
        shutil.copytree(data_path, workdir)


        # --- natrix2: reference database from database/ ---
        # The PR2 database (~300 MB) is not part of the repository. It is copied from
        # the database/ folder in the Natrix2 main folder into the test folder.
        import pytest
        for db_file in ["pr2db.5.0.0.fasta", "pr2db.5.0.0.tax"]:
            target = workdir / "database" / db_file
            if target.is_file():
                continue
            source = Path("database") / db_file
            if not source.is_file():
                pytest.skip("PR2 database missing: " + str(source) +
                            " - please run the pipeline first (download).")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(str(source), str(target))
        # dbg
        print("results_illumina_testrun/mothur/pr2/mothur_out_raw.summary results_illumina_testrun/mothur/pr2/mothur_out_raw.taxonomy", file=sys.stderr)

        # Run the test job.
        sp.check_output([
            "python",
            "-m",
            "snakemake", 
            "results_illumina_testrun/mothur/pr2/mothur_out_raw.summary",
            "results_illumina_testrun/mothur/pr2/mothur_out_raw.taxonomy",
            "-f", 
            "-j1",
            "--use-conda",
            "--conda-prefix",
            os.path.abspath(".snakemake/conda"),
            "--keep-target-files",
            "--configfile",
            os.path.abspath("config_presets/illumina_testrun.yaml"),
    
            "--directory",
            workdir,
        ])

        # Check the output byte by byte using cmp.
        # To modify this behavior, you can inherit from common.OutputChecker in here
        # and overwrite the method `compare_files(generated_file, expected_file), 
        # also see common.py.
        common.OutputChecker(data_path, expected_path, workdir).check()
