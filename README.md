# Job App That Doesn't Suck

1. Install [Python](https://www.python.org/downloads/) [Google Chrome](https://www.google.com/chrome/) or Edge, and [Claude Code](https://claude.com/claude-code), and sign in to Claude Code.
2. Open a terminal in this folder. Type `.\run` to start and `.\stop` to quit. Double-clicking `run.bat` and `stop.bat` works too.
3. Add a resume (PDF or Word). Then open **Looking for** and check the job titles and locations.
4. Click **Find jobs**. Later, **Check for new jobs** gets only what was posted since.
5. Sort and filter the table. **Applied** adds a job to the applied list with notes. **Hide** removes it.

**Form filler (Edge or Chrome)**

Original plugin by njordi.

1. In the app, open **Browser add-on** and follow the three steps. Then fill in **Application details**.
2. Open a job application with the app running and press **Start filling**. Click a box to fill it. You press Submit yourself.

- Resume, jobs and notes are saved in `data/` on this computer. Delete that folder to start over. Applied jobs stay forever; other jobs are removed after 45 days.
- Resume text goes to Claude, without email or phone number.
- LinkedIn jobs are collected in the background, a few pages at a time, while the app is running. Leave it running to build a bigger list.
- LinkedIn and Indeed are read without an account. Their rules don't allow automated reading, and they may block it at times. Turn either off with its button.
- US job list: a free public list from Stapply (stapply.ai), CC0. Nothing about you is sent to them.
- Local businesses: Overture Maps Foundation (overturemaps.org). Place lookup © OpenStreetMap contributors. Town list: US Census Bureau.

Tests: `.venv\Scripts\python -m pip install -r requirements-dev.txt`, then `.venv\Scripts\python -m pytest`
