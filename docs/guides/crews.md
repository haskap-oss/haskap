# Crews

A **crew** is a conversation with Haskap that several people share, each on their own Haskap.
The person who starts it hosts it: the conversation, its plan and its runs stay on their
Haskap. Each member's Haskap keeps a copy that follows it, and what a member says there goes
to the host's Haskap. Crews is off unless you turn it on.

Crews is one of Haskap's [Experiments](experiments.md), with voice calls and
custom entries: it shows only once the Experiments are installed, from the install-size step of the desktop
app's first start (`./setup.sh --experiments`), or later from **Settings > System >
Experiments**.

Crews runs on Linux x86-64 and ARM64 (glibc 2.28 or later), macOS on Apple silicon and Windows
x64. Elsewhere Settings, Crews says it cannot run on this computer yet.

## Turning Crews on

In **Settings, Crews**, turn the **Crews** switch on. Haskap asks for:

1. the name your teammates see, and
2. your Haskap password,

then emails you a code, as it does when you change your password. Once the code is right,
Haskap makes a key for this computer (an Ed25519 key in Haskap's settings folder, readable by
you only) and starts listening for the people you add. Turning Crews off stops it: no one can
reach this Haskap until you turn it on again. Your people, your crews and their
conversations stay.

## Your people

Only people you add can reach your Haskap, and only people you added can be brought into your
crews.

1. Choose **Add a person**. Haskap makes a link (`haskap://add#…`). Send it to them in any chat
   you already use. It works once and stops working after 10 minutes.
2. They choose **Open a link** in their Settings, Crews and paste it.
3. You both see six emoji. Check together, in person or on a call, that they are the same six
   in the same order. Not by text message: someone who could change the link on its way could
   change the message too.
4. Each of you chooses **They match**. You are now in each other's **Your people**. If the
   emoji differ, choose **They're different**: nobody is added.

The six emoji are derived from both Haskaps' keys, the link's secret and a random value from
each Haskap (36 bits), so a link copied by someone else cannot be completed without both of you
seeing different emoji. The joining Haskap commits to its value before it sees the other's and
reveals it after, so nobody in between can search for values that make the emoji agree: they
get one guess in about 69 billion. Both of you need a Haskap from December 2026 or later. The
link's secret is 128 bits, and a Haskap that sends five wrong secrets within an hour is refused
for the rest of it. **Remove** takes someone out of
your people: they can no longer reach your Haskap except for the crews you are both in, which
keep going (its lead can **Take out** someone in a crew's Crew settings).

## Starting a crew

In a conversation of yours with Haskap, @mention one of your people (the **@** list shows
**Your people** first). The conversation becomes a crew named after it, and they are brought
in. **Make it a crew** in the conversation's **⋯** menu does the same and lets you choose
its name and several people at once.

Someone brought into a crew is in it at once, unless they turned on **Ask before joining a
crew** (Settings, Crews, under their name). Then the crew waits under **Asked to join** in their
Settings, Crews (and the bell says so) until they choose **Join** or **Decline**. Until then
they are not a member, so no vote or step waits for them. The crew's conversation says that they
were asked, and then that they joined or said no.

A crew's conversation has a strip at its top: its name, everyone in it (a person shown faded
cannot be reached now), who hosts it, **Bring people in** and **Crew settings**.

- A teammate's message shows on the left with their name and initials.
- A message that @mentions only people goes to them without Haskap answering it, even while
  Haskap is working. Any other message is for Haskap too: Haskap answers it as soon as no one
  else is speaking, knowing who said it. Each answer is paid on the host's connections, so a
  teammate's messages start at most 20 of Haskap's turns in 10 minutes; past that they still
  reach everyone, unanswered, and the chat says so once.
- `@all` is for the agents in the conversation, not the people, who see every message anyway: a
  message with it is never only for people. Yours, on the host's Haskap, asks every agent there. A
  teammate's goes to Haskap, as a teammate's @mention of an agent does, and their **@** list does
  not offer it.
- Which agents may join by themselves, and their places, are the host's: **In this chat** on a
  member's Haskap lists the agents there without those switches
  ([Open to join](agents.md#open-to-join)).
- On a member's Haskap, a message waits as **Sending…** until the host's Haskap has it.
  Files are sent from the host's Haskap only. Planning, answering Haskap's questions and
  starting the plan happen on the host's Haskap; a member's copy says so. The steps a member
  owns run on the member's Haskap (below).
- A member who @mentions one of their own people brings them in too (when the crew lets them):
  the member's Haskap introduces that person to the host's.

A crew has at most 12 people. Two people with the same name are told apart by a number ("Sam",
"Sam 2"), so a name or an @mention names one person; names never carry invisible characters
(text-direction overrides, zero-width spaces).

## Steps on each person's Haskap

When Haskap plans in a crew's conversation, it knows who is in the crew and what each person's
Haskap can run: the catalog entries installed there and the connections it can use (their names
only, such as `codex`; never a key or an account). Each Haskap says so when it says hello, about
every ten minutes. Haskap gives each step an **owner**, sharing the work out as the people ask;
the plan card shows it on the step ("Runs on Sam's Haskap", or "Runs on your Haskap" on Sam's
copy). A step with no owner runs on the host's Haskap, as any plan's step does. A step done by
one of your saved agents, a step on a machine, and a check run on the host's Haskap.

A step's owner needs its entry installed on their Haskap, not on the host's, so the host's
**Start** does not wait for that step's install, sign-in, connection or accounts. Nobody else
in the crew needs it either.

A [custom entry](custom_entries.md) counts as installed on someone's Haskap when they have added the
very version the host has: Haskaps name it to each other by the hash of its folder, never by its name.
**Share** in the Catalog sends it to the crew. When a step of one is offered to a Haskap without it, the
offer says to ask for it, and the step goes on by itself once it is added there.

## When someone doesn't have the agent a step needs

Nobody waits for an install, unless the crew asks for it. By the crew's **When someone doesn't
have the agent a step needs** rule:

**Use what's installed** (the default). Haskap gives a step only to someone whose Haskap has its
entry. When the people ask for someone whose Haskap doesn't have it:

1. **An entry like it that theirs has** does the step on their Haskap: any coding agent's
   **change** (Codex CLI, Claude Code, Gemini CLI, OpenCode, Aider and the others) makes the
   change its task asks for in the working copy, so one stands in for another. It takes the same
   required inputs and makes what the planned one must make. Other entries never stand in for
   each other, even when their entry points share a name (Ruff's and ShellCheck's **check** read
   different languages). The plan card says so: "Runs on Sam's Haskap · in place of Codex CLI,
   which theirs doesn't have".
2. Else it **runs where its entry is installed**: on the host's Haskap when that has it, else on
   another member's that has it. The plan card says whom it was asked for: "Sam's Haskap doesn't
   have Codex CLI, so it runs on Ray's Haskap". On Sam's copy it adds "Install it to take steps
   like this" with the Catalog's install, for next time: nothing waits for it.
3. When no one in the crew has it, the host's Haskap runs it, and its **Start** offers the install
   as it does for any plan.

A Haskap that has not said what it has yet keeps the step it was given. When the plan runs, a step
offered to a Haskap that turns out not to have its entry goes on at once the same way: on the
host's Haskap when that has it, else offered to a member's that has it, each said in the crew's
chat. Only when nobody else can run it does it wait for its owner to install it, as the wait rule
below says.

**Ask them to install it.** The step stays theirs, and their Haskap asks them to install it:

- **On the host's plan card**, the step says so: "Sam's Haskap doesn't have Codex CLI yet: Sam is
  asked to install it. The step waits up to 1 hour for them, then: run it on the host's
  Haskap." When no one else in the crew has it, nor the host's Haskap, the card says the step
  would end if Sam doesn't install it. **Run it here instead** and **Give it to Ana** (someone
  whose Haskap has it) change who runs it; each makes a new version of the plan, so the yes the
  crew's rule asks for is asked again. Start does not wait for the install.
- **On Sam's copy**, their step offers **Install Codex CLI** on the plan card, and their yes reads
  **Yes, and install Codex CLI**. It uses the Catalog's install, as installing anything else does.
- **When the step is offered** and its entry still isn't installed there, the offer reads
  "needs Codex CLI installed on your Haskap" with **Install and run** (it starts once installed,
  as Accept would) and **Decline**.

Under either rule, a step that cannot start for another reason on its owner's Haskap (a sign-in,
a connection) waits, saying what to do, with **Try again**. It doesn't fail the step.

Installing is never automatic unless the person turns on **Install what this crew's steps need**
in their Crew settings for that crew (off by default). It installs catalog entries only, from
the Catalog; a licence, a sign-in or a confirmation still asks them.

### How long a step waits

A step waits for its owner to start it (to accept it, sign in, come back from pausing their
steps, or install what it needs when the crew asks them to) as long as the crew's **Time to start a step** rule
says: 15 minutes, 1 hour (the default), 4 hours or 1 day. Then **If they don't start it in
time** decides:

| Rule | Then |
|---|---|
| Host runs it (default) | the host's run takes it back and runs it as any of its steps |
| Give it to a teammate | it is offered to a member whose Haskap has its entry (their wait starts anew) |
| End it | the step ends, saying why |

When the choice cannot be done (the host's Haskap doesn't have the entry, or no one else has
it), the next is tried, ending last. While everything is paused, the clock stops. A step whose
run has started has no deadline while its owner's Haskap still runs it (running out of usage
has its own rule): the host's Haskap asks it every minute, and when that Haskap no longer has
the step, or can't be reached for as long as the rule above lets a step wait, the step goes on as
**If they don't start it in time** says. So do the steps of someone who leaves the crew or is
taken out, at once. Each of these is a line in the crew's chat.

The host's strip lists each step waiting for its owner, with until when and what then happens,
and **Run it here** (when the host's Haskap has its entry) and **Give it to …** to decide now.

When the plan runs, the host's run reaches the step and offers it to its owner's Haskap with:

- what the step does (its entry and entry point, or its extracted agent),
- its task, with what earlier steps handed it, and
- a copy of the run's working copy (its files only: never `.git`, a link or anything else).

The owner's Haskap runs it as a run of their own, on their connections and with their approval
mode for it (their **Crew work**, below), from that copy. When it ends, their Haskap sends back
the change it made (as a Git patch) and the files of its outputs. The host's Haskap checks the
patch before Git applies it (no path outside the working copy, none in `.git`, no link made),
puts the outputs with the run's, and Haskap's checks then check the change and the outputs as
they check any step's. A step that failed, was stopped, or that its owner declined ends failed
in the host's run, saying who and why. If the host's run is stopped while a teammate's step runs,
the step is taken back on their Haskap; resuming the run offers it again.

Each offer, acceptance and result is a line in the crew's chat.

## Your Crew work

On a member's Haskap, the strip shows **Crew work**: how your Haskap takes the steps offered to it
in that crew. You change it in **Crew settings**.

| Crew work | A step offered to you | What it made |
|---|---|---|
| Ask | waits for your **Accept** or **Decline** in the strip | you approve it on your run's page |
| Checks pass | starts for you | kept for you when its checks pass; otherwise you are asked |
| Full auto | starts for you | kept for you |

It never goes past the crew's **How much runs without asking** rule. An entry that asks you to confirm
before it runs is never started for you: **Accept** asks for that confirmation first. While you
pause your steps, a step offered to you waits; your running steps of that crew pause.

## A yes before a new plan starts

Each new version of the plan waits for the yes the crew's **Approving a new plan** rule asks:

- **People it affects**: those whose steps it adds, changes or takes away since the plan that
  last ran (the lead when it affects no one but the host);
- **Everyone**; or
- **Only the lead**.

The person starting it counts as a yes. The strip shows **Yes** to each person it waits for, and
the host's **Start** says whose yes it still waits for. A yes can be taken back until it starts.
When someone is away, the host or the lead can choose **Don't wait**: the version starts with the
yes it has, and everyone sees a line saying who chose it. Someone who leaves or is taken out is
no longer waited for.

## When someone runs out of usage

When a step's owner runs out of usage (their run pauses for its allowance), and the crew's
**When someone runs out of usage** rule is **Move their step**, the host's Haskap takes the step back and offers
it to another member whose Haskap has its entry installed, who has not paused, and can be reached.
The chat says who it moved to. With **Wait for them**, or with no one able to run it, it waits for its
owner and the chat says so.

## Teammates' agents

When the host brings one of their saved agents into the crew's conversation, the others see it as
theirs ("Ray's Reviewer"). Its definition goes with the conversation, so **Save a copy** under its
message makes a copy of it one of your agents ("Reviewer from Ray"). The copy is checked as any
agent file you import: it gains no project context, no Web access, no model chain and no
authorization.

## Each in their own language

A crew has no shared language: each person reads it in the language they chose (Settings,
System, Language), on their own Haskap.

- **The crew's lines** (who joined, a rule that changed, where a step went) travel between
  Haskaps as their English and the names and numbers in them, so each Haskap shows them in its
  own person's language. So does Settings, Crews, and the rules.
- **What people write** is shown translated. Each person's Haskap translates the others'
  messages for them with that person's own model, on their own connection. On a member's copy
  of a crew, it also translates what the host's Haskap and its agents said. A short burst of
  messages is one request, and a message already in your language is left as it is.
  **Translated · Show original** under a message shows what was written; the original is always
  kept and is what every Haskap sends. Code, commands, file names and addresses are kept as they
  are. Plans, steps and anything you approve are never translated: you approve what will run.
  **Translate teammates' messages** in Settings, Crews turns it off (it is on until you do).
- Haskap answers each person in the language they wrote to it in.

## Rules

Each crew has rules. Under each rule, Settings says what the chosen button does, and the line
changes when you pick another.

| Rule | Choices | A new crew's default |
|---|---|---|
| Approving a new plan: whose yes a new version needs | People it affects, Everyone, Only the lead | People it affects |
| Pausing the whole crew (anyone can always pause their own steps) | Only the lead, Anyone | Only the lead |
| Adding people | Only the lead, Anyone | Anyone |
| When someone runs out of usage | Move their step (to a teammate whose Haskap can run it), Wait for them | Move their step |
| How much runs without asking: the most automatic Crew work anyone may choose | Ask, Checks pass, Full auto | Checks pass |
| When someone doesn't have the agent a step needs | Use what's installed (one like it, or where it's installed), Ask them to install it | Use what's installed |
| Time to start a step (to accept it, sign in, or install when asked) | 15 minutes, 1 hour, 4 hours, 1 day | 1 hour |
| If they don't start it in time | Host runs it, Give it to a teammate, End it | Host runs it |
| When the crew is inactive: how long it stays open with no activity | Stays open, 7 days, 30 days, 90 days | 30 days |

**New crews start with** in Settings, Crews holds your defaults: a crew you start copies them.
In a crew someone else starts, theirs apply. The crew's **lead** (at first the person who
started it) changes the rules for that crew alone in **Crew settings**, and everyone sees a
line in the chat for each change. The lead can **Hand over** the lead to anyone in the crew,
and **Take out** anyone but the host: their Haskap is told (once it can be reached), gets
nothing more of the crew, and their steps go on as the rules above say.

Anyone can pause their own steps. A member can **Leave** (the lead too: the lead goes back to
the host): their steps of the crew stop on their Haskap, nothing more of it is taken, and the
host's Haskap is told now or, when it can't be reached, later (for up to a week). The host
cannot leave their own crew: **End** it instead. Everyone's copy then says it ended, and each
step given to a teammate comes back: it runs on the host's Haskap when its entry is installed
there, or ends. The conversation stays, the host's alone again.

A crew with no activity ends on its own, as **When the crew is inactive** says. Messages, plan
changes, steps, rule changes and people joining or leaving are activity; the crew's own quiet
lines are not. The day before, everyone is told in the conversation ("ends tomorrow"), and any
activity keeps it open. A host's Haskap that was off past the limit tells first and ends it no
sooner than a day later. On a member's Haskap, Crew work in a crew goes back to **Ask** after 7
days with no activity (unless you chose it again since), so a step offered after a long silence
waits for your yes; the strip says so until you choose your Crew work again.

## How Haskaps reach each other

Haskaps talk over [Iroh](https://www.iroh.computer/) (QUIC, end to end encrypted with each
Haskap's key), directly when they can and otherwise through a public relay that n0 runs, which
sees only ciphertext. Every connection is checked on each request: someone you added; for a
crew, its host (on a member's Haskap) or its members (on the host's); or, while you are adding
someone, only the adding messages. Anyone else's connection is closed before anything is read.
See [Security](../reference/security.md#crews).

The host numbers every change to the conversation and keeps the last 400 for members who were
away; a member that missed more gets a fresh copy of the conversation (its last 400 messages).
A long catch-up goes in several messages, each under the 2 MiB a message may be; a copy too
large for one keeps its latest messages and leaves out what a member's page needs least (older
plan versions, past runs). A member's message carries an id, so one sent twice is said once.

A Haskap that can't be reached is tried again after 15 seconds, then after twice as long each
time, up to 10 minutes, and at once when it reaches the host again; a step's copy is given
longer to send the larger it is, so a slow relay doesn't send it again and again.
