# TMEM106B software from another computer

For the reproducible December 7 study build, use the first row. The package release and the two review branches serve different purposes.

| What you need | Where to get it |
| --- | --- |
| Frozen study software | [Source at 4cc25ca0](https://github.com/siamakenna/tmem-neuron-aligner/tree/4cc25ca00c275ec1fc991a7590ebfbdfddddcfc4) · [Download that exact source ZIP](https://github.com/siamakenna/tmem-neuron-aligner/archive/4cc25ca00c275ec1fc991a7590ebfbdfddddcfc4.zip) |
| CPython 3.12 Linux dependency bundle and checksums | [December 8 wheelhouse release](https://github.com/siamakenna/tmem-neuron-aligner/releases/tag/tmem106b-cp312-wheelhouse-20261208) |
| Installable toolkit candidate 0.1.2rc1 | [Source at f134b635](https://github.com/siamakenna/tmem-neuron-aligner/tree/f134b635e1e30d497dec416c2849a29e7116cd0f) |
| Roster and count-agreement software | [Source at a507a4a](https://github.com/siamakenna/tmem-neuron-aligner/tree/a507a4a74f5fae06ccbf5d4457510ed442c6d49e) |
| Workstation integration | [PR #23 and current checks](https://github.com/siamakenna/tmem-neuron-aligner/pull/23) · [Integration commit 3b563151](https://github.com/siamakenna/tmem-neuron-aligner/tree/3b56315123e832b25893d9234f10735387c982f4) |
| Queue locking, output ownership and scheduler reconciliation | [PR #24 and current checks](https://github.com/siamakenna/tmem-neuron-aligner/pull/24) · [Candidate commit ffab03d5](https://github.com/siamakenna/tmem-neuron-aligner/tree/ffab03d5b283d635c871df0fb4cfc0b0f41b32fc) |

To check out the frozen study revision with Git, start in a directory where `tmem-frozen` is available as a new folder.

```bash
git clone --filter=blob:none --no-checkout --single-branch --branch handoff/public-access-20261214 https://github.com/siamakenna/tmem-neuron-aligner.git tmem-frozen &&
git -C tmem-frozen switch --detach 4cc25ca00c275ec1fc991a7590ebfbdfddddcfc4 &&
git -C tmem-frozen rev-parse HEAD
```

The final command should print `4cc25ca00c275ec1fc991a7590ebfbdfddddcfc4`. Follow the instructions at that revision for the study software and use the linked release for its Linux dependencies.
