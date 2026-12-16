# Security policy

## Reporting a problem

Please report a security problem privately, through GitHub's private vulnerability reporting:
https://github.com/harmonify-org/harmonify/security/advisories/new

Never report it in an issue or a discussion: everyone can read those.

Include what you can of:

- what the problem is and what someone could do with it;
- the harmonify version, as `harmonify --version` prints it (it says when the release is a beta or nightly);
- the system (Windows, Linux or macOS, and its version) and the AI in use (Claude, GPT or your own AI service);
- the steps to reproduce it, or a proof of concept;
- where you found it (a file and line, a command, a log), with any secrets removed.

Don't test against other people's computers, phones, accounts or data.

## What happens next

- We reply within 5 working days.
- We agree with you on what the problem is and how serious it is.
- We fix it in the next release, then publish a security advisory for it.
- We credit you in the advisory if you want.

## Supported versions

Fixes go into the next release of every channel. Older releases are not patched, so keep harmonify up to date.

## Secrets

harmonify never needs your signing passwords, keys or AI logins in an issue, a log or a report. If you shared one
by mistake, change it, and tell us through the private route above.
