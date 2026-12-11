# Help assistant

The **?** button in the lower corner of every page (across from the sidebar) opens Help: a small chat for questions about
using Haskap. Ask in your own words ("How do I open Haskap on my phone?"); it answers from
Haskap's own documentation and shows the sections it used as links.

* It runs on the model Haskap's planner would use, through the same connection, so a question
  costs like a short chat turn (on a pay-per-use key, at most 8 model requests). With no model
  connected it answers with the matching documentation sections only.
* It can look at this computer's state, read-only: whether browser access is on and its
  addresses, the gateway's state, VPNs found, the firewall, how many devices have certificates,
  which model connections are set up (names only, never keys) and whether Crews is on.
* It can offer a button, done only when you press it: **Open** a page of Settings or Help, or
  switch **light** or **dark** (with **Confirm**). It never acts by itself, and never offers
  anything that weakens security (turning access on or off, making or revoking device
  certificates), changes a password or an email address, deletes work, enters a key or spends
  money: for those it tells you which page does it.
* **New chat** starts over. One chat is kept at a time; earlier ones stay in Haskap's settings
  folder like other conversations.

The page itself is meant to make sense without it.
