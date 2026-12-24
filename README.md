# Job App That Doesn't Suck

1. Install [Python](https://www.python.org/downloads/), [Google Chrome](https://www.google.com/chrome/) or Edge, and [Claude Code](https://claude.com/claude-code), and sign in to Claude Code.
2. Get the app: click **Code**, then **Download ZIP**, and unzip it somewhere it can stay.
3. Double-click `run.bat` to start and `stop.bat` to quit. The first start takes a few minutes.
4. Add a resume (PDF or Word). Then open **Looking for** and check the job titles, experience and locations.
5. Click **Full search**. After that, **New jobs only** is a faster way to get what was added since.
6. Sort and filter the table. **Applied** adds a job to the applied list with notes. **Hide** removes it.

**Update:** double-click `stop.bat`, copy the new files over the old folder, then start it again. Your `data` folder stays.

**Form filler (Edge or Chrome)**

Original plugin by njori.

1. In the app, open **Browser add-on** and follow the three steps. Then fill in **Application details**.
2. Open a job application with the app running and press **Start filling**. Click a box to fill it. You press Submit yourself.

- Resume, jobs and notes are saved in `data/` on this computer. Delete that folder to start over. Applied jobs stay forever; other jobs are removed after 45 days.
- Resume text goes to Claude, without email or phone number.
- **AI scoring** under **Looking for** is on to start. Every job gets a points score, then Claude reads the best 120. **Score more with AI** does the next ones. Off, only points are used. Claude is still used to read the resume, search the local web and fill forms.
- If Claude runs out, the app keeps working with simple rules. It may miss some local employers, leaves harder form questions blank, and can't write drafts.
- LinkedIn is off to start, because it blocks often. Turn it on under **Looking for**. Its jobs are collected in the background, a few pages at a time, while the app is running. Leave it running to build a bigger list.
- LinkedIn and Indeed are read without an account. Their rules don't allow automated reading, and they may block it at times. Turn either off with its button.
- US job list: a free public list from Stapply (stapply.ai), CC0. Nothing about you is sent to them.
- Local businesses: Overture Maps Foundation (overturemaps.org). Place lookup © OpenStreetMap contributors. Town list: US Census Bureau.

Tests: `.venv\Scripts\python -m pip install -r requirements-dev.txt`, then `.venv\Scripts\python -m pytest`
