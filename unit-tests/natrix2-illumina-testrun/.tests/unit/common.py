"""
Common code for unit testing of rules generated with Snakemake 5.32.2.
"""

from pathlib import Path
import subprocess as sp
import os


class OutputChecker:
    def __init__(self, data_path, expected_path, workdir):
        self.data_path = data_path
        self.expected_path = expected_path
        self.workdir = workdir

    def check(self):
        input_files = set(
            (Path(path) / f).relative_to(self.data_path)
            for path, subdirs, files in os.walk(self.data_path)
            for f in files
        )
        expected_files = set(
            (Path(path) / f).relative_to(self.expected_path)
            for path, subdirs, files in os.walk(self.expected_path)
            for f in files
        )
        unexpected_files = set()
        for path, subdirs, files in os.walk(self.workdir):
            for f in files:
                f = (Path(path) / f).relative_to(self.workdir)
                if str(f).startswith(".snakemake") or "logfiles" in f.parts or "multiqc_data" in f.parts or "database" in f.parts:
                    continue
                if f in expected_files:
                    self.compare_files(self.workdir / f, self.expected_path / f)
                elif f in input_files:
                    # ignore input files
                    pass
                else:
                    unexpected_files.add(f)
        if unexpected_files:
            raise ValueError(
                "Unexpected files:\n{}".format(
                    "\n".join(sorted(map(str, unexpected_files)))
                )
            )

    def compare_files(self, generated_file, expected_file):
        compare_smart(generated_file, expected_file)


# --- natrix2: smart compare ---
import subprocess as _sp

# Files with timestamps: only check that they exist
_ONLY_EXISTS = (".html", ".zip", ".hdf5")


def compare_smart(generated_file, expected_file):
    name = str(generated_file)

    # 1. Reports with date/time -> only check that they exist and are not empty
    if name.endswith(_ONLY_EXISTS):
        if os.path.getsize(generated_file) == 0:
            raise AssertionError("File is empty: " + name)
        return

    # 2. Identical byte by byte? -> passed
    if _sp.run(["cmp", "-s", str(generated_file), str(expected_file)]).returncode == 0:
        return

    # --- natrix2: mothur bootstrap rule ---
    # Raw mothur output: ignore (bootstrap) confidence values, compare taxa
    if name.endswith("mothur_out_raw.taxonomy"):
        import re
        def _taxa(p):
            with open(p, "rb") as f:
                return sorted(re.sub(rb"\(\d+\)", b"", f.read()).splitlines())
        if _taxa(generated_file) == _taxa(expected_file):
            print("NOTE: same taxa, only different bootstrap confidence values: " + name)
            return
        raise AssertionError("Taxon assignment differs from the reference: " + name)

    # 3. Same content, only in a different order? -> passed
    #    FASTQ/FASTA are compared as whole records (header + sequence + quality)
    #    so that sequence and quality cannot get mixed up.
    gen, exp = _records(generated_file), _records(expected_file)
    if sorted(gen) == sorted(exp):
        print("NOTE: same content, only in a different order: " + name)
        return

    raise AssertionError(
        "Content differs from the reference: " + name +
        " ({} vs. {} records)".format(len(gen), len(exp))
    )


def _records(path):
    with open(path, "rb") as f:
        lines = f.read().splitlines()
    name = str(path)
    if name.endswith((".fastq", ".fq")):
        # FASTQ: always 4 lines per read
        return [tuple(lines[i:i + 4]) for i in range(0, len(lines), 4)]
    if name.endswith((".fasta", ".fa", ".fna")):
        # FASTA: header line + all sequence lines up to the next header
        recs, cur = [], []
        for line in lines:
            if line.startswith(b">") and cur:
                recs.append(tuple(cur))
                cur = []
            cur.append(line)
        if cur:
            recs.append(tuple(cur))
        return recs
    # all other files (tables, text files): line by line
    return lines
