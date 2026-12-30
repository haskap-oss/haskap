# Experiments

Haskap's **Experiments** are features of Haskap itself that are still being shaped. They are
off, and hidden, until you turn them on, and you can turn them off again at any time. No install
size turns them on by itself ([Install sizes](../install/sizes.md)).

## What they are

There are three now:

- **Crews.** Share a conversation with people you trust, each on their own Haskap, over an
  end-to-end encrypted connection. Plan together, and run steps on a teammate's Haskap under
  their own controls ([Crews](crews.md)).
- **Voice calls in a group chat.** Talk with Haskap and the agents in a conversation by voice.
  Each reply is said aloud as it is made, you can talk over a member to stop it, and the call's
  stage shows what a member shares: a drawing, slides, a picture from the Library or a report.
  An approval or a run change you say is said back to you first and done only on your yes, with
  the same approval mode and limits as the buttons in the chat.
- **Custom entries.** Programs of your own in the Catalog, for jobs you repeat: made once, then
  any agent or plan can use them ([Custom entries](custom_entries.md)).

## Turning them on

- **Desktop app:** the install-size step of the first start offers them with a checkbox,
  **Also turn on the Experiments**.
- **From source:** `./setup.sh --experiments` turns them on, beside any size.
- **Later:** **Settings > System > Experiments** turns them on.

They turn on at once, and nothing is downloaded. Only voice calls need a download: the voices they
speak with and the tools a call's stage draws and shows slides with (about 240 MB, and voice
input's own engine when it is missing). Your first call shows the size and asks before it
downloads them, once. If the download fails, the call says why and offers to try again.

## Turning them off

**Settings > System > Experiments** turns them off. Until they are turned on, and after
**Turn off**, Haskap shows none of them: no Crews section in Settings, no **Make it a crew**, no voice
call button, no **Custom** tab or **New entry** in the Catalog, and their routes refuse. Help does not
talk about them either. Turning them off keeps every custom entry you have and what your calls
downloaded.

While they are off, a saved agent or workflow that uses a custom entry shows that step as missing, says
why, and does not run without it ([Custom entries](custom_entries.md#turning-them-off)).

## New features start here

Every new feature of Haskap itself starts as one of the Experiments, beside Crews, voice calls
and custom entries, and moves out only when the Haskap team decides it is ready. New or updated catalog
entries and fixes never go here: every entry works as it does without Haskap, so none of its
features is held back. [AGENTS.md](../../AGENTS.md) says how a feature is put under the
Experiments.
