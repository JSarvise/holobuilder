# Changelog

Every app version, newest first. The app updates itself; the same notes show in its update banner.

## 0.3.17 (2027-01-02)
Upgrades: In general works again.
### Fixes
- Upgrades: In general no longer stops with "Run incomplete".

## 0.3.16 (2026-12-31)
Better teams and Holomem Boards in more searches, and Refresh leaves the results on screen as they are.
### Improvements
- Holomem Rating chooses which songs to search for you (you can still tick your own), and is faster with a team per song.
- Event Song Score can find better teams for a song.
- Several songs, a maxed account and unlimited Cubes and Hexas get better Holomem Boards. Some of these searches take longer.
- Multi Live also tries Easy and Normal, and shows the difficulty that scores best.
- Searches on your boards as they are take less time.
- Upgrades shows the game's icons for Performance, Sense and Technique.
### Fixes
- Refresh no longer changes the teams and boards of a search already on screen. If your account changed, the page tells you.
- An update no longer stops because File Explorer is showing one of holobuilder's folders.

## 0.3.14 (2026-12-29)
New Upgrades page: which card to get or raise next, for a song or for a Holomem Rating.
### New
- Upgrades shows the cards that raise your score the most, the team each one plays in and how to get it.
### Improvements
- Searching one song by Max is faster and can find better teams.
- The app uses less memory, and frees it when you stop using it.

## 0.3.13 (2026-12-28)
Holomem Rating by Max takes about a third of the time per song, so it now searches every song by default.
### Improvements
- Repeating a search after you reopen the app is faster.
- Resets have no minimum gain by default.
### Fixes
- Cancelling a search no longer affects another one that is still running.
- The page tells you when some teams could not be scored.
- Holomem Rating: changing an option clears the old answer.
- Challenge Live: a route fits on a phone screen.

## 0.3.12 (2026-12-27)
Search with any Member Power-Up you type, and a Refresh now updates every page you have open.
### Improvements
- Optimizer and Challenge Live: the options have a Member Power-Up field; type another value to search with it, and Reset brings yours back.
- Refresh signs in to your account once instead of twice, and the other pages you have open show the new data when you go back to them.
- Holomem Rating: once a search ends, songs go from the highest Rating to the lowest, and a song that has just come out is offered too.
- Running from source: the Refresh button reads only your account and pulls; run refresh.cmd for new cards, songs and events.
### Fixes
- Event: early in a chapter, the forecasts for Total Score and Song Score no longer come out several times too high.
- Holomem Rating: the songs in "If you reach these scores" show their title, never a code.

## 0.3.11 (2026-12-25)
The new optimizer can take longer on some searches, but the teams it finds should be better.
### Improvements
- Every mode now plans the Holomem Boards and the Connect cards together, so the same cards usually score higher.
- Event Points on Highlight tries more different sets of members before it picks the best teams.
- Songs sung by everyone also place their Connect cards by the real score.
### Fixes
- Parkview: Scan all areas works on Windows in any language.
- Fixed a case where FUWAMOCO songs spent Board Points on yellow nodes that gave no bonus.
- Searches and team details with Luna 0121 no longer fail or lose teams when members tie.
- Sorting by Max, a team's details lead with the same Max as the list.
- Some searches that never finished now do.

## 0.3.10 (2026-12-18)
Keep a Connect card in its socket, and Holowork counts node bonuses as the game does.
### Improvements
- Optimizer: a Connect socket can be set to Keep only, so its card stays there.
- Holowork: Protect also keeps the Connect cards that raise the protected nodes; Hexa rewards show as a range.
- Challenge Live, and searches with Optimize Holomem Boards off, are faster.
### Fixes
- Holowork: the node bonus counts Connect cards, as the game does.
- The Achievements label in the side bar fits on one line.

## 0.3.9 (2026-12-17)
New Achievements and Holowork pages, and Memory Bonus counts every poster.
### Improvements
- Achievements: a new page with your progress to the next rank, by unit and by holomem.
- Holowork: a new page that picks the holomems for each work slot and says whether to start now or wait.
- Collection: filter by holomem portrait and by Connect shape; Limit Break is now called SP Train, as in the game.
- Compare and Copy team are removed.
### Fixes
- Memory Bonus counts posters up to 170 (it stopped at 50).
- A tied PASSIVE Activation Rate UP goes to the card placed earlier in the team, as in the game.

## 0.3.8 (2026-12-16)
Card thumbnails show their level at full size again, and Highlight counts event songs a little more.
### Improvements
- Highlight: event songs now count for 55% of the draw estimate (was 50%).
### Fixes
- Team cards and the card pickers of Compare and Holomem Board draw the card's level as the game does, no longer shrunk with the name.

## 0.3.7 (2026-12-15)
Holomem Board gets a test mode, and Challenge Live plans its floors better.
### New
- Holomem Board: Test mode tries nodes and Connect cards (Lv 1 or 2) without changing your data.
- Challenge Live: pick the difficulties to show, and press a chart with no planned boards to plan it.
### Improvements
- Challenge Live finds better teams on each floor, also by chance; Connect avoids needless socket changes.
### Fixes
- Combo-gated SPECIAL skills (Ririka) are checked at each SPECIAL, and boards start from your account's real boards.

## 0.3.6 (2026-12-11)
Searches keep the better teams they found before, and Settings can make them quieter.
### New
- Settings: Quiet mode (one search worker per core) and Low priority, both off by default.
### Fixes
- Repeating a search, adding a filter or switching between Expert and Hard no longer loses a better team it showed before. Sort by Max also finds more top teams.

## 0.3.5 (2026-12-09)
In general and Highlight show the difficulty each song is played on, and Event Points with Multi Live ranks teams by your own Event Pt.
### New
- In general and Highlight show each song's difficulty (Expert or Hard) and level in the game's colours, and how much Hard gains over Expert when a song moves to Hard. Highlight picks each pool song's difficulty with the team's final setup.
- Highlight can sort Event Song Score by Max, also with Multi Live (FEVER).
- Event Points with Multi Live (FEVER) ranks teams by the Event Pt they give you, your part of the room. The room's total is in the Multi Live calculator of a team's details. Copy and Export use the same figure.
- Team cards show the card's own name, and the leader her outfit. Pinned cards find a card by holomem, card or outfit.
- Leader outfits and pinned cards show their art.
### Fixes
- A copied Highlight team reads "Highlight · Event Pt", with its space, and a chapter is no longer named twice.
- Challenge Live: a team's details no longer fail when Secondary targets are set.
- Long names and figures no longer run out of their boxes; what cannot fit shows in full on hover.

## 0.3.4 (2026-12-07)
The deck's Score Bonus breakdown now accounts for Koyori's Score Support and Luna's Activation Rate UP.
### Fixes
- Koyori 0124's Score Support now counts towards Active when her skill condition is met.
- Luna 0121's Activation Rate UP now counts towards Passive. When eligible members tie, the deck panel uses their displayed slot order.
- The Event Pt note now shows how the room's Multi Score counts in both Point Rally and Score Challenge.
- On Highlight, Event Song Score now stays selected with Multi Live (FEVER) off and ranks teams by their own score.

## 0.3.3 (2026-12-06)
Scores follow the game more closely, and Gacha counts pulls on select banners.
### New
- Gacha counts pulls on "Take your pick!" banners with their own rates, free and normal draws together.
- Gacha shows when the game counted more pulls on a banner than your history has.
- The song timeline shows how strong each skill is in each window.
### Fixes
- A Score Support granted by an ACTIVE now adds to the Leader outfit's Score Support, as in the game.

## 0.3.2 (2026-12-05)
More skills are supported and Expected scores are more accurate.
### New
- Skills can now depend on who the Leader is.
- An ACTIVE can grant Score Support while it is active.
- When a new skill is unfamiliar, the other cards stay available.
### Fixes
- Comparing Leaders could count an activation bonus twice and show too high an Expected score.

## 0.3.1 (2026-12-04)
Challenge Live: the best team for a stage, and a route to the stage you want.

### New
- **Challenge Live** has its own page, with the tower and the stages you have cleared.
- **Find teams** gives teams for a stage and their chance of clearing it.
- **Plan route** plans the plays up to the stage you pick, within your Cubes and Hexas.
- **Hard or Expert:** it says which one gives more and by how much, also when it is the one you picked.

### Fixes
- **Highlight, In general and Every song,** with your Cubes and Hexas, no longer fill sockets with Connect cards that add nothing.
- **Connect cards that change nothing** stay where you have them.
- **Connect on many songs at once** is shared out better, for a little more score.

## 0.3.0 (2026-12-03)
A new optimizer engine: better teams and boards, a much faster Holomem Rating, and less memory.

### New
- **A new engine for every goal,** by Expected or by Max.
- **Hard or Expert:** it picks the one that gives you more.
- **Highlight** teams stay within your Cubes and Hexas.
- **Every song:** pick a song and its boards are made for it.

### Fixes
- **Safer updates:** if one is cut short, your data stays.
- **Songs sung by everyone** get better boards.
- **Players below level 25** can search with their own Cubes and Hexas.
- **Running from source on Windows** no longer needs a C compiler.

## 0.2.23 (2026-11-26)
- **The new songs' own score factor.** The game's 1.3.0 update gives five songs a factor on every note: Holiday Dream ×1.0904, TAKO∞TAKOVER ×1.0855, Zettai Chuusei Nanonanora ×1.0214, Whisper Whisper Whisper ×1.0164 and SUNAO ×0.9807. Before this version, the scores, Event Points, Event Song Score and comparisons involving these songs were off by that much.
- **Sort by Max is a real Max search.** On Score and Event Song Score, teams are now ranked by their Max, as in Holomem Rating, and each team is shown on the board that gives it the highest Max. Before, the Expected search's teams were re-sorted.
- **Holomem Rating tries each song's Hard.** With a team per song, each song's Hard chart within your level is checked too, and the song moves to Hard when it rates higher; the list names the chart. Max rows are shown on their best board.
- **Board plans on the chart you play.** With your account's boards planned, a Hard play is planned on the Hard notes; before, every plan was valued on Expert's. Score's Hard check is faster.
- **Maxed boards buy red nodes only for the leader**, the only board where they score.
- **Steadier Optimizer page.** A change of goal, song, holomem or option cancels the running search, and Cancel stops it whatever goal started it. A row's details, compare and export use the request its answer was found with, and each goal sends only the options it uses.

## 0.2.22 (2026-11-25)
- **Must include, Ban and the leader lists offer every card.** They listed only the cards on your account; now every card the game has is there, yours first and the rest marked "not owned" (a card you do not own plays with Cards set to Maxed account).
- **Fewer stale answers.** With one song, Sort by Max and Expected are separate searches (the Hard check runs only on Expected); in Event, raising "Teams to show" searches again, and Live Boost no longer re-runs an Event Song Score search. "Exhaustive search", which did nothing, is gone.

## 0.2.21 (2026-11-25)
- **The new leader node and the Red Star Cube.** The game's update adds a red node to every Holomem Board that raises the whole team's Active Skill activation rate by 10% while that holomem leads. The optimizer scores it (before this version, a refresh after the update made searches and board plans fail) and plans it only on the leader. It costs a new material, the Red Star Cube: with your account's materials it is planned only once you hold some; with Unlimited materials, or on a maxed account, it is always available. The Inventory and the board plans list the new material.
- **The four new cards.** Sakura Miko (Behold, the Elite Santa!), Ninomae Ina'nis, Shiori Novella and Himemori Luna (Resplendent Princess Symphony) are in. Miko's and Luna's Active Skills need 2 or more Cute members, and Luna's Passive raises the Skill Activation Rate of 2 Cute members as well as their Sense; teams are built around these conditions.
- **Hard against Expert on one song.** A song search shows its answer, then checks the song's other chart within your level; when its best team scores at least 0.5% more, the page switches to it ("Show Expert" goes back). With Sort by Max, Multi Live or AUTO the page says the check was not made. Every song can start from a level ("From a level").

## 0.2.20 (2026-11-24)
- **Highlight draws the event song more often.** The chapter's event songs now take half of the draw between them, and the rest of the pool shares the other half equally (before, every song was equally likely). The search, the "whole pool" mean and the per-song chart use the same draw; the pool list shows each song's chance. A pool with no event song, or only event songs, is still drawn evenly.
- **"Up to level" replaces Easy / Normal / Hard / Expert.** Pick the hardest level you clear, as on the Member leaderboard: each song is played at its hardest chart at or below that level (with 25, a song whose Expert is 28 is played on its Hard, and an Expert 25 stays Expert). It applies to one song, to Every song and to Highlight, where each pool song uses its own chart. At 30 / Any every song stays on Expert, as before.

## 0.2.19 (2026-11-21)
- **Event Points with Multi Live (FEVER): the Event Pt shown are a solo Live's.** Teams are still ranked for a multi Live whose fever succeeds, but the big number is now what the team earns on its own score without FEVER, as without the switch: the room's MULTI SCORE depends on who you play with, so the Multi Live Event Pt calculator is back under it to work out a real room's points. Each team still shows its MULTI SCORE contribution and its score without FEVER.
- **Run it from source:** the *Source code* files on the Releases page are an old snapshot; clone the repository or use the green *Code* button's ZIP.

## 0.2.18 (2026-11-21)
- **Multi Live (FEVER) in the Optimizer's Options.** For a Multi Live whose fever succeeds, every note inside the song's fever section adds 1.5 times its score to the room's MULTI SCORE, so the best team can change. With the switch on:
  - **Score** and **Event Song Score** rank teams by your contribution to the room's MULTI SCORE: your score plus 1.5 × what you score inside the fever section (no song bonus: that one counts only for your event record). Fillers in a private room can see which team adds most to the room, on one song or on Highlight.
  - **Event Points** ranks teams by the Event Pt of that multi Live, assuming the other 4 players each bring what your best team brings.
  - Each team shows its contribution, its score without FEVER and the FEVER bonus; on Highlight as the mean over the pool, with its Max.
- **The installer is one click away:** the README's download link now downloads `holobuilder-setup.exe` directly.

## 0.2.17 (2026-11-20)
- **Fix: a team's details showed your boards from before a refresh.** After a refresh, the Optimizer kept the details it had already computed. The same team, searched again, still showed the old boards' Overall Power, Holomem Board Bonus and Member Power-Up Bonus. Now a refresh drops what was kept and computes the team on screen again. Every new search does the same, and the server no longer reuses the boards it read before the refresh. On the refreshed boards the details match the game's Unit Score Details: Overall Power, each line and the Unit Score.

## 0.2.16 (2026-11-20)
- **Fix: "Not enough required materials" after a refresh.** The board plan's materials compared what the plan needs with the cubes and hexas read when the page first opened a team's details. After refreshing the account from the Optimizer, a new search planned within your new materials but was still checked against the old ones, and could read as short when it fits. Every new search now reads your materials again.
- **Holomem Board plan: drag the holomem strip** to scroll it, and order or filter it with the small controls above it. Sort by Changes, Resets (most nodes to remove first), Unlocks or Generation (grouped under each generation's name). Show all holomems, only the boards with resets, or only the ones whose Connect cards move. The team stays first, in its order.
- **Fix: the selected team's panel** sometimes covered only part of the width while its details loaded.
- **Export search works in the app.** It now opens a save dialog in your Downloads folder; before, the app silently dropped the file.

## 0.2.15 (2026-11-19)
- **Event: past events.** "Past events" opens any event on record with the same view as the running one: the borders of each region with their charts and heatmaps, the top 100, your rank, tier and medal, and its Event Bonus rules when they were kept. Nothing of it changes the Optimizer, which plans the open event as before. Events from before the 24/7 tracker show what is on record: your medal and the final borders.
- **Replay a finished chapter.** A slider shows the chapter as it stood at any moment: the borders, the forecast made then, your standing and the top 100, with what really happened drawn beside the forecast.
- **A better forecast of the borders.** Each tier's final is now read from the share of the final that past chapters of the same region and tier had in at this point, and its range from how far earlier forecasts at this point missed. Re-made on every finished event with only the events before it: the Event Pt forecast misses by a median 9 % half-way through a chapter and 5 % at three quarters (it was 21 % and 18 %), and its range holds the final about 8 times in 10 (it was 3 to 5). Song Score and Total Score forecast from each other within a few percent; with no past event of the kind they show none, where they used to overshoot several times over.
- **Song rankings show their own medal**, with the song's jacket, and the past events list labels Event Pt as Event Pt in a Score Challenge.

## 0.2.14 (2026-11-19)
- **Fix: "the wallet cannot fund a plan for this team"** showed on a team's details when another team's details were still being computed (opening one team while another was loading, most often on a Highlight pool). It was never the materials: two board plans at once evicted each other's scorer. Plans now run side by side with the same numbers as one at a time, and a plan that could not be scored says so instead of blaming the wallet.
- **Event Pt view: the Multi Live calculator in its own window.** It was a block between the figures and the cards that made the view taller than Score's and left the five cards below the leader. It is now a tile under the big Event Pt that shows the last result and opens the calculator in a window: the room's MULTI SCORE + your score = the Event Pt, with what it counts (Event Bonus, Live Boosts, HoloPass, Highlight or length bonus).
- **Fix: a Highlight team's Unit Score** stayed a loading bar; it now shows the Unit Score of the board its details show. On Event Pt the Highlight row no longer shows a Max tile, which a pool cannot have.
- **A smaller window:** the figures beside the big number move under it instead of being cut off.

## 0.2.13 (2026-11-19)
- **Board plan with your materials: the interval nodes split across the team.** When the planner chose how many interval (Act.CD) nodes each member's Holomem Board takes, it ranked each board's counts on its own, and missed the splits that only win together (one member giving up its interval nodes so that another's skill fires more often). It now screens every combination and scores the best ones exactly. On our test account, 8 of the 31 rows of a one-song search rise (up to +0.9 %), 2 move down by 0.02 % and the first is unchanged; the search is about 5 % faster, and a Highlight pool plan gains up to 0.2 % in about 30 % less time. Contributed by namirin1 ([pull request #1](https://github.com/JSarvise/holobuilder/pull/1)), the project's first outside contribution.

## 0.2.12 (2026-11-18)
- **Event: plan a later chapter.** In a Spotlight event the Optimizer's header shows one face per chapter, the running one ringed. Pick another chapter and the search plans for it: its Event Bonus holomem and cards, its event song and its Highlight pool. The choice lasts while the page is open; the next visit starts on the running chapter.
- **Highlight: the board plan and the Connect cards for the whole pool.** A Highlight team's details planned the Holomem Board and dealt the Connect cards on one song of the pool. They now value the mean over the pool (up to six charts of a larger one) and deal the Connect cards for each song's singers, mixing them while the pool's mean rises: on our test account +4.3 % on a 4-song pool and +3.1 % on a 15-song one. The details take about 9-13 s. The search's list of teams is unchanged.
- **Fix: a first refresh** on a new install read Holomem Rating's songs before it had fetched them; the song table now comes with the first master tables.
- **Fix: the Optimizer's song header** cut the facts under the title (in Event, the song's length and its length bonus never showed); they now wrap onto a second line. An empty box no longer shows beside the goal outside Event.

## 0.2.11 (2026-11-17)
- **Running from source on Python 3.15:** the searches run about 7-17 % faster, with the same answers, as in the app. Install Python 3.15 beside 3.13 and run `setup.cmd` (or `./setup.sh`): holobuilder moves to 3.15, and the refresh steps that read the game's pictures, Live2D and chibi models and the game client's version run in a second environment, `.venv-assets`, on 3.13 (UnityPy, which reads them, has no 3.15 build yet). The old `.venv` stays aside until the new one works, and comes back if anything fails. Python 3.13 alone works as before. Already running from source: `update.cmd` brings this version and keeps your Python, and at its end says whether Python 3.15 is installed and what to run. See "Two environments" in docs/run-locally.md.

## 0.2.10 (2026-11-17)
- **Faster searches, the same answers.** "In general" on a maxed account is about 14 % faster (71 → 61 s on our PC, before the newer Python below). A search no longer scores again the teams it already scored (its second start and its final settle repeated up to 40 % and 95 % of theirs), the leaders' every-song reference teams are scored once, and Python's garbage collector no longer walks the workers' caches over and over (about a fifth of each team's score on the search's sample). A song search's Max now comes with its refinement (about 4 % faster). The answers are the same, to the last digit.
- **Team details with the score distribution about 7 times faster** (9.4 → 1.3 s on a maxed song): the exact law of the run score is merged in C, with the same numbers. The Event search scores its first row's distribution too: an Event search on your account is about 25 % faster.
- **The app runs on Python 3.15:** its Windows build runs this code about 7 % faster on "In general" and 13 % on one song, with the same numbers. Running from source stays on Python 3.13: the data refresh needs UnityPy, which has no Python 3.15 build yet, so it gives the same answers, a little slower.
- **Board planner on HiGHS 1.16.** Between board plans the planner finds equally good, it now and then picks another node: on our test account one "In general" best team moved by 0.04 %.

## 0.2.9 (2026-11-15)
- **Faster "In general" on a maxed account:** about 10 s less (about 12 %), close to its time before 0.2.8's combination search. Each team's songs are now spread over every worker instead of one team a worker, the songs the team list already scored are not scored again, and the C core screens the frequency-count combinations about 1.5 times faster. The answers are the same, to the last digit.

## 0.2.8 (2026-11-15)
- **Better teams in "In general".** For each song, every combination of the members' activation-frequency node counts is now tried (before, a few rounds of the best single change) and the best one is checked on its real board. The best teams score about 0.17 % more on average (up to 0.36 %), none less, and some move up the list (one from #13 to #7). An "In general" search on a maxed account takes about 80 s instead of 70.
- **Faster song and Highlight searches** (about 10 %): the cooldown screen reuses its work across the combinations it tries; the answers are the same.

## 0.2.7 (2026-11-14)
- **Fix: Holomem Rating, "One team for every song" on one Holomem Board setup.** A team's details planned a board of the shown song's own, so on every song but one they read 2.5 to 6.8 % above the team's row, with another slot order. They now show the team on its one board, as the row was scored: the same Expected Score, Max, Unit Score, slot order and board plan on every song.
- **Fix: Holomem Rating, switching songs.** When the same team was found for two songs, picking the other song showed the first song's details for a moment, with a false warning that the details differ from the row (by up to about 5 %). The details now load for the song picked.
- **Export search:** a small button beside an answer (Score's status line, Holomem Rating's heading and the Event goal's list of teams) saves a .json file with your options, the page's last requests and what came back. Attach it when you report a problem; it holds no login or player ID.
- The Event search's progress no longer reads "undefined / 3" while it reads the best teams' boards.

## 0.2.6 (2026-11-14)
- **Better teams on a maxed account: every Connect card in one place.** The team's Connect cards and the bench's are now dealt together on every song, so a team can take a bench card that lifts it more, a bench singer keeps the card her song bonus wants, and no card counts twice. The #1 rises on one song (+0.17 % on EXPERT) and on the every-song average (+0.69 %); a team's details show the bench's Connect cards too.
- **Searches that miss fewer leaders.** Every class of leader is searched (an outfit that raises one stat gets the sets it favours), each leader's song sample is weighed for her, and each leader's best team is re-scored on every song: every-song searches now find teams they used to miss (+0.2 % at levels 25-30).
- **Score Support ties as the game breaks them:** when two members tie for a Score Support, the slot order the team plays decides (it moved 35 of 300 strong teams by up to 0.45 %).
- **Your account: freed Board Points spent again.** When a search drops an activation-frequency node, the points it frees buy other nodes when that scores more (+0.03-0.19 %).
- **Speed:** a song's chart is prepared in one call of the C core (one song ~15 % faster). Every-song and Highlight searches on a maxed account take about 70 s and 13 s, a little longer than 0.2.5 for the dealing above.

## 0.2.5 (2026-11-13)
- **Running from source: `update.cmd`** (`./update.sh` on Linux) brings each new version from GitHub, runs setup when the packages changed, then refreshes. A plain `git pull` stops with "Your local changes ... would be overwritten by merge: data/cards.json" once a refresh has added cards; `update.cmd` sets those cards aside and the refresh adds them back. **This first time, update by hand** (the folder has no `update.cmd` yet): `git checkout -- data/cards.json`, `git pull`, `setup.cmd`, `refresh.cmd` ([Run it from source, Updating](docs/run-locally.md#updating)).
- **Refresh about four times faster** (35 s to 9 s on a typical account). It signs in once instead of five times, keeps one connection to the game open, reads your own event rank without pauses, and fetches the 54 Holomem Rating reward borders four at a time. What it brings in is the same as before.
- **Fix:** opening a page (Collection, for example) while the Optimizer was still working could leave it stuck on "Loading the catalogue..." with nothing clickable. The pages now load whatever the Optimizer is doing.
- **Holomem Rating:** the last answer stays when you move to another page and come back, with the song and team you picked. In "one team for every song", the strip shows the five members and the title names the leader.
- **Member Power-Up Bonus:** when a search raises your cards' levels ("My cards, upgraded", "Maxed account"), the line in the team's Unit Score Details is underlined; hovering says how much the search's levels raise the rate and about what the line is with your cards as they are.

## 0.2.4 (2026-11-12)
- **Event Song Score: sort by Expected or Max.** Options has a Sort by control on the Event Song Score goal; every team of a one-song search now carries its Max (every Active fires) and its Max Event Song Score, and sorting by Max ranks and shows them by it (not for Highlight, a random pool with no single best run).
- **Click a team's card for its full detail.** In the Optimizer (Score, Event and Holomem Rating), clicking any of a team's six cards opens the same card screen as Collection: its level, Bloom and Limit Break as the search scored them beside your own, its skills, Outfit Skill, stats and event bonus; the arrows step through the six cards.

## 0.2.3 (2026-11-12)
- **Score pace, redesigned.** Clicking a bar of the Score distribution now shows a clean curve: each Special's score in one row above it, the grades at its left edge, and under it a strip that shows, stretch by stretch between Specials, what those runs gained or lost against an average run. The lane's title says the gap at the end and the stretch that decided it; hovering gives the gap, the 8-in-10 band and that stretch's gain at any moment. With no bar picked, the strip shows where runs spread apart.

## 0.2.2 (2026-11-12)
- **Fix (update now):** in 0.2.1 a team's details in the Optimizer (Unit Score, Skill uptime, the Holomem Board plan) could stay loading after a search. They load again.
- Skill uptime: nothing runs past the right edge any more (the last Active chances, the song's end time, the Score pace's last figures), and a Special's badge no longer covers the Active chances under it.

## 0.2.1 (2026-11-12)
- **Holomem Rating, a new goal in the Optimizer.** Climb one holomem's high-score ranking: your rating on her (your three best songs of hers, each worth its highest score / 5,000, rounded up), your rank and the next reward border, and the songs that count for her, each at its hardest chart up to the level you Full Combo. Two searches, with her leading (a play counts for the leader): **a team per song**, ranked by Max (every Active fires: the ranking keeps your best run) or by Expected, with the rating each song would reach and what it adds to your top three; or **one team for every song**, ranked by the rating it leaves, on one board setup for every song or a setup per song. Refresh reads your records, the songs you own and your rank on every holomem.
- The score headers keep their figures in fixed places from the first paint, and every-song rows no longer show an empty Max slot.
- A refresh on a fresh install creates the folders it writes into.

## 0.2.0 (2026-11-11)
Every update since 0.1.45 together, on a renewed code base; the first seven points are new since 0.1.62.
- **Safer by default (update now).** The local server answers only its own pages: every request must name it as 127.0.0.1 or localhost, every change needs the page's own session key, and the scripts it loads from a CDN are checked against their hashes. Uninstalling removes only what the install put there, never a folder it did not create; the installer that runs updates is replaced with every update; the collection editor saves only a collection the app can read, and never empties one; the refresh writes its files whole.
- **Better teams within your materials.** A one-song search whose best teams are re-planned within your Cubes and Hexas now weighs each team's activation-frequency nodes while it plans them, and keeps every team the plain order would have planned (#1 on We are GAMERS !!!! EXPERT +0.85 %).
- **Activation chances as the game rolls them.** When two Specials that raise the Activation Rate are live on the same check, the larger one counts (the score used to combine them), and Skill uptime shows each chance as the game holds it, in tenths of a percent (76.7 %, not 77 %).
- **Score pace.** Click a bar of the Score distribution and Skill uptime shows the score the runs that end there have by each Special and at the end, against an average run, with the grades they pass and about when. Exact, from the same calculation as the bars. The row's p10 / p50 / p90 line is back under its score.
- **Compare keeps your nodes** where it costs nothing: the plan made from scratch prefers the nodes you already have, so it sells far fewer.
- **Your player level counts:** the planners no longer buy board nodes above it.
- **Sturdier searches:** a worker process that dies no longer hangs a search, and a search names every file it needs that is missing and what builds it.
- **Linux.** holobuilder runs from source on Linux, with the game under Proton: `setup.sh`, `refresh.sh` and `start.sh` find Steam, the game's Proton prefix and your account by themselves, and the C kernels build there too. The desktop app stays Windows-only.
- **Much faster searches, with much less memory.** One song with your account takes about 22 s instead of 37 s, every song on a maxed account about 53 s instead of 4 min, Highlight with your account about 15 s instead of 101 s (measured on an 8-core PC, 16 workers). A search's peak memory drops from about 12 GB to about 4.5 GB, and the number of worker processes follows the PC's RAM.
- **Searches that find better teams.** Boards planned within your materials try three plans per team and keep the best (up to +1.9 %); every-song searches also try each leader on the team its outfit favours, so leaders such as Noel / Soleil Kiss are no longer missed; and the searches weigh each team's activation-frequency nodes song by song, which raises the #1 on some songs and every-song averages by 0.1-1.9 %.
- **Maxed account with the game's real Board Points:** 361 per holomem, what the game gives at max level, instead of the cost of the whole board (453).
- **Park: Free Chats.** Every Free Chat you have read, where each conversation stands and who is in it, kept across refreshes; *Scan all areas* (Settings) reads every area at once.
- **Export a team** as a `.hbteam` file, with its score note by note in a `.csv` beside it, to send to someone who checks a result or a possible bug.
- **Renewed code.** Lint, formatting and type checks on every change, tests on Windows and Linux, comments that describe the code as it is, the largest modules split, and a test guard that keeps tests from writing into your data.

## 0.1.62 (2026-11-10)
- Every-song searches with boards the app plans (a maxed account, or yours with unlimited materials) now choose each team's activation-frequency nodes song by song, as the one-song search does: until now every board bought all of them on every song. The 50 teams served are scored that way on every chart, so their averages rise 0.1-1.9 % (the plain average stays beside each) and the order changes: on a maxed account over every EXPERT chart another team is #1 (3,969,840; the old #1 is now 4th at 3,968,517). A team's details on a song use the same choice. Searches on your boards as they are, or planned within your materials, give the same results as before.
- Faster searches with the same results: a team's boards for the different songs now share the work that does not depend on the song. An every-song search with your account and planned boards takes about 29 s instead of 31 s, and on a maxed account about 53 s instead of 55 s even with the new step (measured on an 8-core PC, 16 workers, with the game open).
- A team's score no longer depends on which of the app's processes computed it: with planned boards the same team could score a few points differently from one run to the next (1-7 points on a song, on about one team in a hundred), because a board's nodes were added up in an order that changed between processes. They are now added in the game's own order.

## 0.1.61 (2026-11-10)
- Same results as 0.1.60, faster with your account and planned boards: the search kept rebuilding the off-team boards for each song's singers, team after team. An every-song search takes about 28 s instead of 48-54 s and Highlight about 15 s instead of 56 s (measured on an 8-core PC, 16 workers); one-song searches and the maxed account are unchanged. The boards planned within your Cubes and Hexas are now most of an every-song search's time.
- Every song on a maxed account runs two searches and merges them; the progress line now says which one is running ("search 2 of 2") instead of looking like the search started over.

## 0.1.60 (2026-11-09)
- Faster searches, and the one-song search now weighs each team's activation-frequency nodes while it searches, so it finds teams it used to miss (a higher #1 on some songs).

## 0.1.59 (2026-11-09)
- Fixes Settings showing the previous version after an update (the Park section was missing).

## 0.1.58 (2026-11-09)
- Park: Scan all areas (turn it on in Settings) reads every area's Free Chats; a plainer Park page.

## 0.1.57 (2026-11-08)
- Song scores now match the game on charts with curved slides: the game also counts each slide's invisible points (hidden relay and curve points) when it shares a team's score among the notes, although they are never scored, so every real note is worth a little less. Scores drop on almost every chart, by 0.7 % on a typical one and up to 12.5 % on charts full of curved slides; a run's first note now matches the game exactly (e.g. 1,301 on Multiverse EXPERT instead of 1,336). The best team on one song is the same; "every song" and Highlight can recommend another, because charts with many curved slides count less in the average.

## 0.1.56 (2026-11-08)
- A team's details on a PC or AUTO search now give the same score as its row: they were scored as a manual run on mobile, so an AUTO row's details read about 30 % high (on one song with the account: 2,491,370 against the row's 1,895,080).
- Export: a new button on every team saves it as a .hbteam file in your Downloads folder, with a .csv of its score note by note beside it, to send to someone who checks a result or a possible bug. The file holds the song and options, the six cards, the numbers shown, and the account data the score uses: your card levels and blooms, Holomem Boards, Cubes/Hexas and Board Points. It holds no login or player ID.

## 0.1.55 (2026-11-07)
- Searches use much less memory: the peak over the measured searches drops from about 12 GB to about 4.5 GB, and the number of worker processes now adjusts to the PC's RAM (14 on a 16 GB PC, 6 on 8 GB), so a normal search fits comfortably on a 16 GB PC. The results are the same.

## 0.1.54 (2026-11-07)
- AUTO: scores are 2.6-5.1 % lower, because they now follow the game's rule: on AUTO the combo never builds up, so no note gets the combo multiplier, and a Special whose Activation Rate UP needs a combo of 100 no longer raises it there. The order of the teams barely changes. Manual play is unchanged: the combo still counts note by note.
- Sort by Max works: each team of a one-song search carries the score it reaches if every Active skill fires, and the list shows and sorts by it (an every-song search is an average and has no Max, so the option is off there). Teams to show shows that many teams, and One per leader picks from every team before the cut.
- With Unlimited Cubes and Hexas, a team's details now give the same score as its row: they showed about 3.6 % less, because the boards of the song's singers outside the team were not planned there.
- The score distribution's percentiles are no longer a little low on long songs (15 to 29 points), and its Max is the team's real ceiling. The Skill uptime chart shows each Active check's chance as the score uses it, with the board's and the team's Activation Rate UP (78 % where it said 55 %) and higher inside a Special that raises it, which it names.
- Lighter and quicker to change options: resets, refunds, branches, targets and a reset's minimum gain no longer restart the search, going back to an option reuses the boards it planned, and every search shares one set of worker processes, so two kinds of search kept ready use about a third less memory (about 16 GB instead of 24 GB, measured with 16 worker processes). The app window at rest uses almost no CPU instead of one to two cores: the leader's figure is drawn at 30 frames a second and, like the cards' shine, stops after 30 seconds without input.

## 0.1.53 (2026-11-07)
- Same results as 0.1.52, faster: the step that places the Connect cards on each team's boards under the song's score-bonus cap now runs compiled, for every team a search scores and every board the refinement tries. With every card maxed, a search on one song takes about 10 s instead of 19 s, on every song about 1 min instead of 2 min 12 s, Highlight about 16 s instead of 40 s; with your account, one song about 22 s instead of 24 s, every song about 49 s instead of 55 s, Highlight about 58 s instead of 67 s (measured on an 8-core PC). Running from source now needs Python 3.12 or newer (3.13 is the tested one): setup names an older one it finds and makes a .venv made with one again.

## 0.1.52 (2026-11-07)
- Same results as 0.1.51, faster event searches: event points on one song about 30 s instead of 33 s, Highlight about 84 s instead of 101 s with your account and 49 s instead of 55 s with every card maxed (measured on an 8-core PC). The search now sends every leader's teams of a round to the workers at once, and the quick screen that picks which teams to score runs on every core while the workers wait.

## 0.1.51 (2026-11-06)
- Maxed account: every holomem now gets the Holomem Board points the game gives at max level (361, read from the game's data) instead of the cost of the whole board (453), which no account can hold. The answers are the same, because every node that adds score fits in 361, and maxed searches are faster: one song about 21 s instead of 29 s, every song about 2.5 min instead of 4 min (measured on an 8-core PC). The maxed board plan now warns when your boards already hold more than that, from nodes that add no score.

## 0.1.50 (2026-11-06)
- A search on every song now also tries each leader on the kind of team its outfit favours: the members strong in the stat it raises, holding the cards it needs. With every card maxed it no longer misses a leader such as Noel / Soleil Kiss, so the recommended team can change and score higher (up to about +1 % on the measured cases); those searches take up to about 15 % longer. On every song with an account's own cards, the test account's answer did not change.

## 0.1.49 (2026-11-06)
- Same results as 0.1.48, faster: a search on one song with your account takes about 25 s instead of 37 s, one with every card maxed about 25 s instead of 38 s, an event search about 27 s instead of 34 s (measured on an 8-core PC). An available update now shows as a band at the top of every page until you update or close it; before, the start screen opened the Optimizer before you could click Update.

## 0.1.48 (2026-11-06)
- Boards planned within your materials: the planner tries two more plans for every team it shows and keeps whichever scores best, so a planned team never scores lower than before and some score higher (up to about +0.2 % on one song, up to about +1.9 % on every song). A row's details open on the very plan it was ranked with, and re-plan when the account or the options change. Searches that plan boards take a few seconds more.

## 0.1.47 (2026-11-05)
- Same results as 0.1.46. After a game update, the account refresh no longer guesses the game's new version: it retries once with the published one and otherwise says the app is waiting for it. The Event page warns when the live borders stop updating during an event.

## 0.1.46 (2026-11-04)
- Same results as 0.1.45. Running from source: the refresh scripts are in `tools/refresh` and `start.cmd` opens the app. A search that hits a missing account file now ends with an error naming the file instead of waiting forever, and the Inventory page says why it is empty. Sign-in and downloads no longer fail with "CERTIFICATE_VERIFY_FAILED" on a Windows that has not yet fetched the needed root certificate (a fresh install, Windows Sandbox): the app and the installer now let Windows check HTTPS certificates. On a PC without the game installed, a search with boards no longer fails with "SkillTreeNode is not in the local master cache": the board prices and point budgets come from the synced data. The Park page no longer logs into the game (which ended the game's own session): it shows the pick saved by the last Refresh. The Free-Style Cosplay Night banners have their art.

## 0.1.45 (2026-11-04)
- Unit Score Details on a chosen song now match the game: Overall Power and Score Bonus include the singing leader's red nodes and the song's yellow bonus; rankings shift slightly for teams whose leader sings.

## 0.1.44 (2026-11-03)
- Board plan: click a socket to read its card and see its whole range on the board.

## 0.1.43 (2026-11-03)
- Score Support passives now go to the members with the strongest Active Skill, as in the game; the Options sheet shows the bonuses each search uses.

## 0.1.42 (2026-10-30)
- Requests name the app (the server is now behind Cloudflare); Live2D's engine downloads from Live2D itself; safer update checks.

## 0.1.41 (2026-10-30)
- Highlight: cleaner whole-pool view (score by song drawn), no explanation list.

## 0.1.40 (2026-10-30)
- Highlight: the bonus follows Live Boosts (+54/50/42 %); 'The whole pool' view with one board and slot order for every song, yellows planned across the pool; clearer Multi Live calculator.

## 0.1.39 (2026-10-29)
- Board plan: hovering a Connect socket no longer flickers.
