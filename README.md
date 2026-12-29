# Knowledge Builder

Turns your own files into a knowledge graph you can check, correct and ask questions about. It runs on your computer.

**[Try the live demo](https://knowledge-graph-builder.pages.dev)**. It is view-only and uses made-up data.

## Start

You need [uv](https://docs.astral.sh/uv/) and [Claude Code](https://claude.com/claude-code), signed in. Docker is optional: it runs Neo4j, which adds search by meaning.

```powershell
docker compose up -d
uv run python -m builder
```

Open http://127.0.0.1:8100. It uses your Claude subscription through Claude Code, so it needs no API key. Press **Fill in the bakery example** to start with a small made-up case.

1. **Describe** your problem and add data: text, PDF, Word, Excel, CSV or JSON.
2. **Answer** a few questions about it.
3. **Shape the plan.** You get two or three designs, shown on a sample of your data. Change the kinds, details, connections, ID columns and test questions by hand or in words.
4. **Build.** If you hit a usage limit, what was read is saved. Press Build again later to carry on.
5. **Improve.** Say what is wrong, or preview a suggested fix. The map shows what would be added and removed. **Test it first** answers your test questions with and without the change and marks each one better, worse, changed or the same. You can switch off any earlier change on the Data tab.

## How it limits made-up facts

| Done by code | Done by Claude |
|---|---|
| Fills in every table row | Suggests what each column means |
| Rejects a fact from text if its quote or names aren't in that text | Reads text and proposes facts |
| Does all counting and adding up | Chooses what to count |
| Flags numbers and names in an answer that aren't in the evidence | Writes the answer |
| Finds sources that disagree, possible doubles, and pages that never name the person they are about | Suggests other fixes, and judges whether two answers say the same |

This lowers the risk but can't remove it. A real quote can still be misread, and a wrong choice of what to count gives a wrong answer. Open **See the counts**, or click a dot to see its source.

## Limits

- 50 MB per upload and 50,000 rows per table. A table that is cut says so.
- Above 300 things, the map opens as an overview. Click a kind to open it.
- Projects are saved in `builder/projects`. Neo4j holds a live copy used for search. Without it everything still works, but search uses words only.

## Settings

Copy `.env.example` to `.env`. There you can switch to the Claude API, choose the Claude model, and choose another search (embedding) model.

## Tests

```powershell
uv run --with pytest python -m pytest tests
```

## Before you put it online

The app has no login, and it only answers on your own computer. Anyone who could reach it could read your projects and use your Claude account, so add a login first.

The view-only demo is safe to publish. It is one finished bakery graph with made-up data, and it has no server and no AI. This makes the website in `demo/dist`:

```powershell
python demo/build.py
```

Then put that folder on any static host, such as Cloudflare Pages:

```powershell
npx wrangler pages deploy demo/dist --project-name knowledge-graph-builder
```

The "Get the app" button links to this repository. Set `REPO_URL` before you build to link somewhere else, or leave it empty to hide the button.

## Made with

[Cytoscape.js](https://js.cytoscape.org) and [fcose](https://github.com/iVis-at-Bilkent/cytoscape.js-fcose) (MIT), and the [Bricolage Grotesque](https://github.com/ateliertriay/bricolage) font (SIL Open Font License).

## License

[MIT](LICENSE). You can use, change and share this code if you keep the copyright notice. The libraries and font above keep [their own licenses](builder/static/THIRD-PARTY-LICENSES.txt).
