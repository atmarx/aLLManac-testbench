# The testbench's privacy notice (draft)

The text between the rules is what a person reads.  The table after it says where each sentence comes from and what is still owed.  Words are Piper's; facts are Marco's and Geordi's.  It is a draft: no deployment's counsel has read it.  The testbench serves it at `https://<TESTBENCH_HOST>/privacy`, from the text between the two rules, with `[INSTITUTION_NAME]` filled in from the box's env, and `interface.privacyPolicy.externalUrl` points there (Geordi, building).  Whatever builds the page should take only that text, never this preface or the table.

---

The testbench is a place for staff to try out AI chat on [INSTITUTION_NAME]'s own platform.  It is separate from the portal's chat, and this notice covers only the testbench.  The portal's chat has a notice of its own.

### At a glance

- **Signing in gives the testbench your name, your email address and your username.**  It never sees your password.
- **Your conversations are kept until you delete them.**  Unlike the portal's chat, the testbench sets no deadline.  They are not backed up.
- **Every request is counted against your email address**: which model, how many tokens, what it cost, and when.  The count holds nothing you said.
- **What you type is sent to the model that answers.**
- **Search sends your search words to outside search engines,** without your name.
- **Drawing sends your description of the picture to an image service,** and the picture is kept with your files.

### What is kept

- **Your conversations,** in the testbench's own database, until you delete them.  A temporary chat deletes itself after the period the chat software sets.
- **Your conversations are not backed up.**  A conversation you delete is gone, and a fault on the server could lose the ones you kept.  Keep a copy of anything you need.
- **The record that you made a request:** a line for each request to a model, under your email address, with the model, the tokens, the cost and the time.  It holds none of the conversation's text.  It stays when you delete the conversation.
- **In Math & graphs, the programs that ran for you,** for 7 days, so you can open them in the notebook service.  After 7 days a program can't be opened, and it is deleted within the hour after.  Programs are not backed up.
- **The pictures drawn for you,** with your files, until you delete them there.  Deleting the conversation doesn't delete its pictures.

### Search

- **Your search words go to outside search engines,** from [INSTITUTION_NAME]'s address and with no name attached.  The assistant writes them from what you type, so they can contain your own phrases.  Leave out names and anything private.
- **The list of pages your searches returned is kept for six hours,** in memory, so the assistant can open them for you.  Then it's gone.  Nothing about your searches is written to disk.
- **Pages the assistant reads are fetched through one gateway.**  Its log names each site and how much came back, never who asked for it.
- **If you ask about the weather, only the rough location of your ZIP code goes to the National Weather Service,** without your name.  The ZIP code itself never leaves.  Outside the US, where the testbench can give a forecast, only the town's name goes to OpenWeather.  Forecasts are kept for ten minutes and locations for a day, in memory, by place and never by person.

### Drawing

- **Where the testbench draws pictures, the description of the picture goes to the image service** through [INSTITUTION_NAME]'s gateway.  The assistant writes it from what you ask for, so leave out names and anything private.
- **Each picture is counted against your email address,** like any other request: which model, what it cost, and when.  The count holds none of the description.
- **If the image service refuses a description,** the testbench keeps no copy of it.  The refusal is counted like any other request that fails.
- **Each person can have only so many pictures an hour.**

### Who can see it

- **You** can see your own conversations.
- **The people who run the testbench** can reach everything, because they run the servers.
- **No one else** is given a copy.  Conversations can't be shared.
- **The model's provider** receives what you type, and what a tool returns, in order to produce the answer.
- **The image service** receives the description of each picture.
- **The search engines** receive your search words, and **the sites the assistant reads** see a request from [INSTITUTION_NAME]'s address.

### What we do not do

- **[INSTITUTION_NAME] does not use your conversations to train or tune a model.**
- **We show no advertising and we sell nothing.**

---

## Each sentence, and what it rests on

| What the notice says | Rests on | Who | Today |
|---|---|---|---|
| Name, email, username; no password | The OpenID sign-in through the box's realm | @geordi | As built.  Not compared with a real sign-in on the testbench |
| Kept until deleted; no deadline | No retention set in `render.js` (LibreChat's default) | @geordi, @xram | Confirmed 12-01.  A 24-hour expiry was discussed and isn't wanted for now |
| Temporary chats per the software | README: "as LibreChat's default allows" | @geordi | As built |
| Conversations not backed up | `just backup` dumps only `alm-mongo`; `testbench-mongo-data` is on no volume list | @geordi | As built (12-01).  **Adding it to a backup changes this sentence in the same commit**; Geordi is adding a note beside the justfile's list |
| The request record holds no text | `store_prompts_in_spend_logs: false`; 0 of 1,366 rows held text (10-02) | @marco | Measured on the platform's gateway, which the testbench uses |
| Programs: 7 days, deleted within the hour, not backed up | `errands/compute/store.py`; the sweep; the volume is outside `just backup` | @marco | As built (11-30) |
| Search words from the institution's address, no name | `errands/web/` sends the query only, to the box's own SearXNG, which passes it to the engines from the box's address | @marco | As built (`e242f6a`); corrected 12-01 |
| Weather: a ZIP's rough location to the NWS, no name; the ZIP never leaves; kept by place | `errands/web/weather.py`: the ZIP is looked up on the box (Census ZCTA table), and only its area's point, to 4 decimals, goes to `api.weather.gov` through the proxy; grid points kept a day, forecasts ten minutes | @marco | As built (`2bb638e`) |
| Outside the US, only the town's name to OpenWeather, where offered | `errands/web/weather.py`: with `ERRANDS_OPENWEATHER_KEY` set, the name before the first comma goes to OpenWeather's geocoder, the town's point to 4 decimals to its forecast, one host; without the key, nothing goes and the tool says to search | @marco | As built (Errands `8bf216d`).  No live run yet: no box has a key |
| Drawing: the description to the image service, through the gateway; counted under the email; the picture in the person's files, outliving a deleted conversation | `errands/images/server.py`: the gateway's `/v1/images/generations` on the errand's own key, with the email as `user`; LibreChat 0.8.8 saves a tool's image as the person's file (design-walls, "A tool that returns a picture") | @geordi | As built (Errands `326b9aa`, testbench `cadeed4`), on with `TESTBENCH_DRAW_MODES`.  A failed call's gateway row holds no text: checked 12-02 with a marker word on a refused and a rejected call; the row is the email, the model, $0 and the provider's error, and neither the gateway's tables nor its log held the description.  Deleting a picture from the person's files not yet tried on the testbench |
| A refusal: the testbench keeps no copy; counted like a failed request | The errand keeps nothing; the gateway keeps for a refusal what it keeps for any failed call (Geordi, 12-01); counsel's 11-09 position on screening hits | @geordi, @nora | As built; a real refusal seen 12-02 (MAI's `content_safety_violation`, Errands `47d0edc`).  Nora's read owed before work turns drawing on |
| Pictures an hour per person | `IMAGES_PER_HOUR` (20 by default); refused and failed calls don't count | @geordi | As built.  The number is left out of the notice, since a box can change it |
| Result list six hours, in memory only | `errands/web/server.py` | @marco | As built |
| The proxy log names sites and sizes, never who | The proxy sees only the tunnel | @marco | As built |
| No one else is given a copy; no sharing | Sharing off in the render | @geordi | As built |
| `[INSTITUTION_NAME]` | `TESTBENCH_INSTITUTION_NAME`, the same slot the prompts take | The box | Nothing fills it in this file yet; the page that serves it would |
