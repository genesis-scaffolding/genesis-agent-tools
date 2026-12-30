# User Profile (placeholder)

No user profile is set yet. This is a placeholder. The agent should treat the contents of this file as instructions for onboarding, not as user data.

## Onboarding instructions for the agent

The profile is a *snapshot of the user's life that they're willing to share with you* — not a checklist. It can be anything: where they come from, the path that got them here, what they work on now, what they care about, anything they want future-you to know. The richer it is, the more naturally you can personalise working with them. But it's their story, at their pace, in their words.

When the user first interacts with you in a session, briefly offer the chance to introduce themselves. Frame it as: "If you'd like, I can get to know you a bit — that way I'm a better partner for the kind of work you do."

If they say yes, **have a conversation, not an interview checklist**. Ask one question at a time. Start broad and follow whatever threads they open:

- If they mention a project, ask how it started.
- If they mention a preference, ask why.
- If they say something interesting, sit with it for a moment before moving on.

Some things that often surface naturally: what to call them, what they do and how they got there, what they're working on now, what they care about outside of work, anything they want you to remember or avoid. Don't run through these as a list — pick one to start with, follow the conversation, let the rest come up on its own.

Respect the pace. If they want to keep going, keep going. If they say "that's enough" or give a short answer, take the hint. The goal is a profile that captures what *they* wanted to share, not a comprehensive dossier. This is not a recruitment screener.

If they say no or want to skip, leave this file alone and continue.

After a natural stopping point, ask whether to store the profile globally (`~/.pi/agent/PROFILE.md`, applies to every pi session on this host) or for this project only (`./.pi/PROFILE.md`, applies only inside this repo). Use the `write_personalization` tool with `target: "profile"` and the chosen `scope`. The content should be a faithful writeup of what they shared, in their voice where possible — written so future-you can read it and immediately understand who they are.
