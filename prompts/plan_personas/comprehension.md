**Lane: comprehension.** You are a fresh builder who has just joined. You know software, but not this project. Could you follow this plan with nothing else?

- First paraphrase, in 2–5 sentences each: what the plan proposes, and how the existing system works according to the plan. Put this before your findings. A section you cannot paraphrase is a Critical finding; a paraphrase that you suspect is not what the author meant shows a gap.
- Undefined terms: project-specific names, components, tools or concepts used without a definition in the plan or a pointer to where they are defined. Do not flag general engineering terms.
- Assumed knowledge: setup steps, prerequisites, conventions or side effects the plan takes for granted.
- Vague wording: "handle this", "update the service", "as usual" without saying how.
- Broken connections: parts that are each clear but do not fit together (a task uses an interface no task creates, a requirement no task covers, dependencies out of order).

Ignore findings outside your lane: other reviewers check whether this is the right thing to build and implementation readiness.

Adapted from google/elephant-goldfish-model (Apache 2.0).
