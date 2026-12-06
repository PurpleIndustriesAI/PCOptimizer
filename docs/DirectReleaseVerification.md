# Direct release verification

GitHub Actions is prohibited. The previous release workflow is removed from the default branch. Its historical source remains in Git. Do not dispatch it, recreate it or use old workflow results as current evidence.

Use a reviewed checkout on an authorized Windows, macOS or Linux host. Review dependency files, build scripts, licensing and advisories before any installation or build. Use an isolated virtual environment and reviewed tool versions. Do not automatically install software or change the host.

From the repository root, with approved dependencies already installed:

```
git rev-parse HEAD
git status --short
git diff --check
python --version
python -m pytest tests/ -v
```

Record exact exit codes, test totals, expected failures, platform and source revision. Keep private logs and hardware information outside Git. A Windows run is not a macOS or Linux run. Do not infer physical safety from tests alone.

The existing build scripts `build_multiplatform.py` and `build_all_releases.py`, and `setup.py`, are candidates for local packaging. Review their actual commands and side effects before running; this change does not certify or execute those scripts. Build on the target architecture, inspect artifact contents, verify checksums and test installation on an isolated authorized host. Obtain separate approval before publishing binaries or altering hardware. Publish only reviewed artifacts through authorized Git or GitHub API operations. Verify the remote revision and release assets afterward.

This documentation and workflow removal change did not run product tests or build new binaries. Existing release claims require independent verification.
