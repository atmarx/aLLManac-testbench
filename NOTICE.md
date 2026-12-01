# The testbench's privacy notice (draft)

The text between the rules is what a person reads.  The table after it says where each sentence comes from and what is still owed.  Words are Piper's; facts are Marco's and Geordi's.  It is a draft: no deployment's counsel has read it.  Where the testbench points its privacy link is the box's choice (`interface.privacyPolicy`).

---

The testbench is a place for staff to try out AI chat on [INSTITUTION_NAME]'s own platform.  It is separate from the portal's chat, and this notice covers only the testbench.  The portal's chat has a notice of its own.

### At a glance

- **Signing in gives the testbench your name, your email address and your username.**  It never sees your password.
- **Your conversations are kept until you delete them.**  Unlike the portal's chat, the testbench sets no deadline.
- **Every request is counted against your email address**: which model, how many tokens, what it cost, and when.  The count holds nothing you said.
- **What you type is sent to the model that answers.**
- **Search sends your search words to outside search engines,** without your name.

### What is kept

- **Your conversations,** in the testbench's own database, until you delete them.  A temporary chat deletes itself after the period the chat software sets.
- **The record that you made a request:** a line for each request to a model, under your email address, with the model, the tokens, the cost and the time.  It holds none of the conversation's text.  It stays when you delete the conversation.
- **In Math & graphs, the programs that ran for you,** for 7 days, so you can open them in the notebook service.  After 7 days a program can't be opened, and it is deleted within the hour after.  Programs are not backed up.

### Search

- **Your search words go to outside search engines,** from [INSTITUTION_NAME]'s address and with no name attached.  The assistant writes them from what you type, so they can contain your own phrases.  Leave out names and anything private.
- **The list of pages your searches returned is kept for six hours,** in memory, so the assistant can open them for you.  Then it's gone.  Nothing about your searches is written to disk.
- **Pages the assistant reads are fetched through one gateway.**  Its log names each site and how much came back, never who asked for it.

### Who can see it

- **You** can see your own conversations.
- **The people who run the testbench** can reach everything, because they run the servers.
- **No one else** is given a copy.  Conversations can't be shared.
- **The model's provider** receives what you type, and what a tool returns, in order to produce the answer.
- **The search engines** receive your search words, and **the sites the assistant reads** see a request from [INSTITUTION_NAME]'s address.

### What we do not do

- **[INSTITUTION_NAME] does not use your conversations to train or tune a model.**
- **We show no advertising and we sell nothing.**

---

## Each sentence, and what it rests on

| What the notice says | Rests on | Who | Today |
|---|---|---|---|
| Name, email, username; no password | The OpenID sign-in through the box's realm | @geordi | As built.  Not compared with a real sign-in on the testbench |
| Kept until deleted; no deadline | No retention set in `render.js` (LibreChat's default) | @geordi | **Owed:** confirm on the box |
| Temporary chats per the software | README: "as LibreChat's default allows" | @geordi | As built |
| Backups | Whether `testbench-mongo-data` is in the box's backup | @geordi | **Owed.**  The notice says nothing about backups until this is known |
| The request record holds no text | `store_prompts_in_spend_logs: false`; 0 of 1,366 rows held text (10-02) | @marco | Measured on the platform's gateway, which the testbench uses |
| Programs: 7 days, deleted within the hour, not backed up | `compute/store.py`; the sweep; the volume is outside `just backup` | @marco | As built (11-30) |
| Search words from the institution's address, no name | `web/` sends the query only, through the egress proxy | @marco | As built (`e242f6a`) |
| Result list six hours, in memory only | `web/server.py` | @marco | As built |
| The proxy log names sites and sizes, never who | The proxy sees only the tunnel | @marco | As built |
| No one else is given a copy; no sharing | Sharing off in the render | @geordi | As built |
| `[INSTITUTION_NAME]` | `TESTBENCH_INSTITUTION_NAME`, the same slot the prompts take | The box | Nothing fills it in this file yet; the page that serves it would |
