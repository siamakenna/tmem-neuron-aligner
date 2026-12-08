# Transfer the verified source branch

The public GitHub repository is the primary source for authorized personal
software. Use an approved networked workstation to retrieve the exact
reviewed branch and commit in the release record. Software release permission
does not clear experimental inputs, results, credentials or private review
archives. Keep them outside the checkout. See [source-only releases](SOURCE_ONLY_RELEASE.md).

```bash
git clone --single-branch --branch "$TMEM_BRANCH" https://github.com/siamakenna/tmem-neuron-aligner.git tmem-align
cd tmem-align
git merge-base --is-ancestor "$TMEM_COMMIT" "origin/$TMEM_BRANCH"
git switch --detach "$TMEM_COMMIT"
test "$(git rev-parse HEAD)" = "$TMEM_COMMIT"
test -z "$(git status --porcelain --untracked-files=all)"
```

For an offline fallback using an incremental Git bundle, start in a separate
directory. Move only reviewed source through an approved channel and into
approved storage. First clone the public base on an approved
networked workstation (or start from a verified local clone with the base
object). Use the handoff's public `TMEM_BASE_BRANCH`, which may be a feature
branch rather than `main`, along with its exact base and release commits:

```bash
git clone --single-branch --branch "$TMEM_BASE_BRANCH" https://github.com/siamakenna/tmem-neuron-aligner.git tmem-align
cd tmem-align
git cat-file -e "$TMEM_BASE_COMMIT^{commit}"
git bundle verify "$TMEM_BUNDLE"
git fetch "$TMEM_BUNDLE" "refs/heads/${TMEM_BRANCH}:refs/heads/${TMEM_BRANCH}"
git switch --detach "$TMEM_COMMIT"
test "$(git rev-parse "refs/heads/$TMEM_BRANCH")" = "$TMEM_COMMIT"
test "$(git rev-parse HEAD)" = "$TMEM_COMMIT"
test -z "$(git status --porcelain --untracked-files=all)"
```

Verify the supplied SHA-256 list before import (`sha256sum -c SHA256SUMS` on
Linux, `shasum -a 256 -c SHA256SUMS` on macOS). If a receiving device
cannot access public GitHub, stage the verified base clone separately via the
approved channel; the incremental bundle does not duplicate base history.
Do not merge branches or upload research inputs. Once the exact checkout is verified, follow
[BIOWULF_SETUP.md](BIOWULF_SETUP.md) and run the smoke job first.

The transfer validates software only. Authentic tracking remains
`NOT_EVALUATED` without separately cleared exact-source metadata, verified
admission and, for accuracy, independent blinded reference labels.
