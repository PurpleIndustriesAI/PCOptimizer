# PC Optimizer engineering standards

Use readable product names with spaces and correct capitalization in titles, descriptions, documentation and interfaces. GitHub repository identifiers use capitalized words separated by hyphens, such as PC-Optimizer and Core-GPU-Lab. Display titles use spaces. Preserve exact package names, commands, paths, URLs and technical identifiers.

Never use GitHub Actions. Execute builds, tests, security checks and packaging directly on authorized development hosts. Target Windows, macOS and Linux where technically feasible. Review dependencies, licenses, security and privacy. Require explicit owner approval before hardware, firmware, power or operating system changes. Commit scoped changes with meaningful rationale and verification notes; verify the remote revision after pushing. Distinguish tests executed, compilation only, estimates and pending hardware validation.

For bounty work, verify official scope, deadline, eligibility, submission rules and acceptance criteria first. Reproduce the problem, review existing fixes, implement a complete scoped fix, test positive and negative cases, review security, and prepare reproducible evidence. Do not claim acceptance or publish private material. Stop submission work when a bounty closes.

## Repository identifier convention

Use strict title capitalization and hyphens between repository words. Preserve standard acronyms. The intended identifier is `PC-Optimizer`. Do not change package identifiers, imports or existing consumers blindly. Actual repository renames require an authorized administrative interface and downstream verification.
