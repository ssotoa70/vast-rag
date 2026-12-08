"""Run the complete integration suite with a fresh native runtime per file."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    tests = sorted((root / "tests" / "integration").rglob("test_*.py"))
    if not tests:
        print("No integration test files found.", file=sys.stderr)
        return 5

    with TemporaryDirectory(prefix="vast-rag-integration-") as directory:
        scratch = Path(directory)
        docs = scratch / "docs"
        docs.mkdir()
        env = dict(os.environ, RAG_DATA_PATH=str(scratch / "index"), RAG_DOCS_PATH=str(docs))
        import_paths = [str(root / "src")]
        if env.get("PYTHONPATH"):
            import_paths.append(env["PYTHONPATH"])
        env["PYTHONPATH"] = os.pathsep.join(import_paths)
        env.setdefault("MallocNanoZone", "0")
        env.setdefault("OMP_NUM_THREADS", "1")
        env.setdefault("TOKENIZERS_PARALLELISM", "false")

        for test in tests:
            print(f"Running {test.relative_to(root)}", flush=True)
            result = subprocess.run(
                [sys.executable, "-B", "-m", "pytest", "-c", str(root / "pyproject.toml"),
                 "--no-cov", "-p", "no:cacheprovider", str(test)],
                cwd=scratch,
                env=env,
            )
            if result.returncode:
                return result.returncode if result.returncode > 0 else 128 - result.returncode

    print(f"All {len(tests)} integration test files passed.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
