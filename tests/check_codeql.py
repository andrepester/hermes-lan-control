"""Exercise the actual CodeQL download step offline with a synthetic credential."""
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/codeql.yml"
JOB = yaml.safe_load(WORKFLOW.read_text())["jobs"]["analyze"]
STEP = next(step for step in JOB["steps"] if "BUNDLE_ASSET" in step.get("env", {}))

# Record the request and emulate curl --fail, including a partial failed transfer.
FAKE_CURL = r"""#!/bin/bash
set -eu
echo "${!#}" >> requests
[[ -z ${GH_TOKEN:-} && "$*" != *synthetic* && "$*" != *--location-trusted* ]] || exit 90
[[ "$*" == *--fail* && "$*" == *"--proto =https --proto-redir =https"* ]] || exit 91
if [[ "${!#}" == https://api.github.com/* ]]; then
    [[ "$*" == *"--header @-"* && "$(cat)" == "Authorization: Bearer synthetic" ]] || exit 92
    result=$API
else
    [[ "$*" != *--header* ]] || exit 93
    result=$PUBLIC
fi
while [[ "$1" != --output ]]; do shift; done
printf '%s' "$result" > "$2"
if [[ "$result" == 403 ]]; then echo "HTTP 403"; exit 22; fi
"""


class CodeQLDownload(unittest.TestCase):
    def check_download(self, api, public, success):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            curl = root / "curl"
            curl.write_text(FAKE_CURL)
            curl.chmod(0o700)
            for name in ("cat", "mv", "sha256sum"):
                tool = "gsha256sum" if name == "sha256sum" and shutil.which("gsha256sum") else name
                (root / name).symlink_to(shutil.which(tool))
            env = dict(PATH=temp, RUNNER_TEMP=temp, GH_TOKEN="synthetic", API=api, PUBLIC=public,
                       BUNDLE_VERSION="v1", BUNDLE_FILE="test.tar.zst", BUNDLE_ASSET="123",
                       BUNDLE_SHA256=hashlib.sha256(b"valid").hexdigest())
            result = subprocess.run(
                ["/bin/bash", "-eo", "pipefail", "-c", STEP["run"]],
                cwd=root, env=env, text=True, capture_output=True, stdin=subprocess.DEVNULL,
            )
            expected = ["https://api.github.com/repos/github/codeql-action/releases/assets/123"]
            if api == "403":
                expected.append("https://github.com/github/codeql-action/releases/download/codeql-bundle-v1/test.tar.zst")
                self.assertIn("HTTP 403", result.stdout)
            self.assertEqual((root / "requests").read_text().splitlines(), expected)
            self.assertNotIn("synthetic", result.stdout + result.stderr)
            self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
            archive = root / "codeql-bundle.tar.zst"
            self.assertEqual(archive.exists(), success)
            if success:
                self.assertEqual(archive.read_bytes(), b"valid")

    def test_api_success(self):
        self.check_download("valid", "unused", True)

    def test_api_forbidden_uses_public_release(self):
        self.check_download("403", "valid", True)

    def test_both_forbidden(self):
        self.check_download("403", "403", False)

    def test_bad_checksum_on_either_route_fails_closed(self):
        self.check_download("corrupt", "valid", False)
        self.check_download("403", "corrupt", False)
