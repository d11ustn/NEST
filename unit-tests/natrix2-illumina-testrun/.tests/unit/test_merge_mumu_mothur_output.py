import os
import sys

import subprocess as sp
from tempfile import TemporaryDirectory
import shutil
from pathlib import Path, PurePosixPath

sys.path.insert(0, os.path.dirname(__file__))

import common


def test_merge_mumu_mothur_output():

    with TemporaryDirectory() as tmpdir:
        workdir = Path(tmpdir) / "workdir"
        data_path = PurePosixPath(".tests/unit/merge_mumu_mothur_output/data")
        expected_path = PurePosixPath(".tests/unit/merge_mumu_mothur_output/expected")

        # Copy data to the temporary workdir.
        shutil.copytree(data_path, workdir)

        # dbg
        print("results_illumina_testrun/finalData/pr2/full_table_mumu.csv results_illumina_testrun/finalData/pr2/OTU_table_mumu.csv results_illumina_testrun/finalData/pr2/metadata_table_mumu.csv", file=sys.stderr)

        # Run the test job.
        sp.check_output([
            "python",
            "-m",
            "snakemake", 
            "results_illumina_testrun/finalData/pr2/full_table_mumu.csv",
            "results_illumina_testrun/finalData/pr2/OTU_table_mumu.csv",
            "results_illumina_testrun/finalData/pr2/metadata_table_mumu.csv",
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
