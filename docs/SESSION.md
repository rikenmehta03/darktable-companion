# Verification log

## Initial source release

Checked on Ubuntu 22.04, Linux x86-64, Intel Core i7-12700F, Python 3.12.12 and Node.js 24.24.0. A fresh build used cached public packages, the pinned AppImage and verified extension inputs. No personal catalog or production account was used.

| Check | Result |
| --- | --- |
| Native selection activation | 11 passed in 85.27 seconds, also covered by the full suite |
| Workstation | 41 passed in 104.95 seconds |
| Hosted service | 23 passed in 0.60 seconds |
| Browser and hosted service together | Passed in 2.51 seconds with two synthetic originals, desktop, keyboard and touch input |
| Release packaging | Rejected missing and unchanged example identifiers. A test configuration passed discovery, private download and gallery checks. |

The native tests include a synthetic RGGB input. This run did not check a real CR3, a fresh upstream download or a newly provisioned private host. The next check is the end-to-end private deployment in the [project plan](PLAN.md).
