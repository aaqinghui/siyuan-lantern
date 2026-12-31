"""No credentials, uploads or remote calls. Use only this run's ZIP and synthetic records."""
from pathlib import Path
import os
import tempfile
import sys
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import REPO, Refuse, sha, require
from draft_candidate import guard
from github_release import assemble
from push_image import records, stage
from registry import index_bytes
from test_registry import build_fixture
from test_release import RAW, V
from test_acceleration import HandoffNotice


def exercise():
    # Verify readiness against synthetic job records, including failure cases.
    case = HandoffNotice("test_only_completed_same_attempt_can_notify")
    case.debug()
    source = Path.cwd()
    before = sha(RAW)
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        verified = root/"verified"
        commit = "a"*40
        inputs = dict(commit=commit, role="fixture", attempt=1)
        with patch.dict(os.environ, GITHUB_SHA=commit, GITHUB_REPOSITORY=REPO,
                        GITHUB_REF="refs/tags/v"+V, RUNNER_TEMP=d):
            os.chdir(root)
            try:
                (root/"platform/artifacts").mkdir(parents=True)
                (root/"review").mkdir()
                for path in ("platform/package.json","platform/package.zip","review/compatibility.json"):
                    Path(path).write_bytes((source/path).read_bytes())
                for arch in ("amd64","arm64"):
                    build_fixture(arch)
                    stage(arch,commit,verified)
                (verified/"index").mkdir()
                (verified/"index/oci.json").write_bytes(index_bytes(records(verified,commit)))
                build = Mock(side_effect=assemble)
                one = guard("prepare", root, inputs, 1, build)
                two = guard("prepare", root, inputs, 2, build)
                require(one == two and one["package.zip"] == before, "different byte stream")
                build.assert_called_once()
                for trial in (dict(inputs,attempt=2),dict(inputs,commit="b"*40)):
                    try:
                        guard("reserve",root,trial,3,build)
                    except Refuse:
                        pass
                    else:
                        raise AssertionError("unbound reservation")
                guard("reserve",root,inputs,4,build)
                try:
                    guard("reserve",root,inputs,5,build)
                except Refuse:
                    pass
                else:
                    raise AssertionError("duplicate intent")
                print("Synthetic readiness passed; five assets assembled once; stale and duplicate blocked")
            finally:
                os.chdir(source)


if __name__=="__main__":
    exercise()
