Linux Kernel Mailing List Review Prompt Generator
=================================================
When humans review code, the best reviewers are most often subject matter
experts (SMEs) who've "seen things" and know where the subtle bugs lie through
hard won experience. This is in contrast to most "generic" code review prompts
which often target vague areas like "security vulnerability". These generic
code review patterns may find things the developer missed but may miss the
real issues that require historical context to be found.

This project attempts to bridge that gap by providing tools to an LLM agent
to extract the top areas of concern for a particular code base or subsystem
and craft a more specific review prompt in line with one an OSS maintainer
might perform by aggregating actual review threads from various LKML mailing
lists, tied to specific technologies/subsystems, and raise the review level
to that of a project maintainer.
