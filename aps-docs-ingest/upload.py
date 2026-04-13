"""
Upload vectors to Cloudflare Vectorize via wrangler CLI.
"""
import re
import subprocess
import time

VECTORIZE_DIMENSIONS = 768
VECTORIZE_METRIC = "cosine"
METADATA_INDEXES = [("source", "string")]


def log(msg: str):
    print(msg, flush=True)


def _run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
    log(f"  $ {' '.join(cmd)}")
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.stdout.strip():
        for line in result.stdout.strip().split("\n"):
            log(f"    {line}")
    if result.returncode != 0 and check:
        for line in result.stderr.strip().split("\n"):
            log(f"    [stderr] {line}")
        raise RuntimeError(f"Command failed (exit {result.returncode}): {' '.join(cmd)}")
    return result


def upload_to_vectorize(ndjson_path: str, index_name: str):
    """Recreate the Vectorize index with metadata indexes, then insert vectors.

    IMPORTANT: Cloudflare Vectorize requires metadata indexes to be created
    BEFORE vectors are inserted. Vectors inserted before a metadata index
    exists will NOT be filterable, even after re-upserting.
    """
    log(f"\n{'='*60}")
    log("Upload to Cloudflare Vectorize")
    log(f"{'='*60}")
    log(f"Index:  {index_name}")
    log(f"File:   {ndjson_path}\n")

    npx = "npx"

    log("Step 1: Delete existing index (if any)...")
    _run([npx, "wrangler", "vectorize", "delete", index_name, "--force"], check=False)

    log("\nStep 2: Create index...")
    _run([npx, "wrangler", "vectorize", "create", index_name,
          f"--dimensions={VECTORIZE_DIMENSIONS}", f"--metric={VECTORIZE_METRIC}"])

    log("\nStep 3: Create metadata indexes (BEFORE inserting vectors)...")
    for prop_name, prop_type in METADATA_INDEXES:
        _run([npx, "wrangler", "vectorize", "create-metadata-index", index_name,
              f"--property-name={prop_name}", f"--type={prop_type}"])

    log("\nStep 4: Waiting for metadata indexes to be ready...")
    for attempt in range(12):
        time.sleep(5)
        result = _run([npx, "wrangler", "vectorize", "list-metadata-index", index_name],
                      check=False)
        if any(prop for prop, _ in METADATA_INDEXES if prop in result.stdout):
            log("  Metadata indexes confirmed.")
            break
        log(f"  Not ready yet (attempt {attempt + 1}/12)...")
    else:
        log("  WARNING: Could not confirm metadata indexes after 60s. Proceeding anyway.")

    log(f"\nStep 5: Insert vectors from {ndjson_path}...")
    _run([npx, "wrangler", "vectorize", "insert", index_name, f"--file={ndjson_path}"])

    log("\nStep 6: Waiting for vectors to be indexed...")
    for attempt in range(24):
        time.sleep(5)
        result = _run([npx, "wrangler", "vectorize", "info", index_name], check=False)
        stdout = result.stdout
        count_match = re.search(r"│\s*\d+\s*│\s*(\d+)\s*│", stdout)
        if count_match and int(count_match.group(1)) > 0:
            log(f"  {count_match.group(1)} vectors indexed.")
            break
        log(f"  Still indexing (attempt {attempt + 1}/24)...")

    log(f"\n{'='*60}")
    log("Upload complete!")
    log(f"{'='*60}\n")
