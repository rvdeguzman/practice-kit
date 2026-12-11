# Exam practice app.  `make run` is all you need day to day.
KATEX  := 0.16.11
MARKED := 12.0.2
VENDOR := app/static/vendor
STAMP  := $(VENDOR)/.katex-$(KATEX)-marked-$(MARKED)

.PHONY: run open free bank vendor test extract ingest audit

PORT ?= $(or $(PRACTICE_PORT),8251)

# Shell: `tailscale serve` PORT to the tailnet and print this machine's ts.net `host:port`;
# prints nothing when tailscale is not running, so the app stays local-only.
TAILNET = $$(host=$$(timeout 5 tailscale status --json 2>/dev/null | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["Self"]["DNSName"].rstrip(".") if d.get("BackendState") == "Running" else "")' 2>/dev/null) \
  && [ -n "$$host" ] && timeout 5 tailscale serve --bg --https=$(PORT) http://127.0.0.1:$(PORT) >/dev/null && echo "$$host:$(PORT)")
SERVE = PRACTICE_PORT=$(PORT) PRACTICE_PUBLIC_HOSTS="$(TAILNET)" uv run --with sympy python app/server.py

# Serve the app at http://127.0.0.1:$(PORT)/, and at https://<this machine>.ts.net:$(PORT)/
# when tailscale is up (PRACTICE_PORT changes the port).
run: free $(STAMP) bank
	$(SERVE)

# Same, and open the page in the default browser.
open: free $(STAMP) bank
	$(SERVE) --open

# Kill every process using $(PORT) and drop its `tailscale serve` mapping.
free:
	@timeout 5 tailscale serve --https=$(PORT) off >/dev/null 2>&1 || true
	@pids=$$(lsof -ti tcp:$(PORT) | sort -u | tr '\n' ' '); \
	if [ -n "$$pids" ]; then kill -9 $$pids && echo "freed $(PORT) (pid $$pids)"; else echo "$(PORT) already free"; fi

# Rebuild bank/build/ (manifest + SVGs) from the Typst problem bank, and bank/build/res/
# (cheat sheet and lecture slides as page SVGs; needs mutool from mupdf).
bank:
	uv run python bank/export.py
	uv run python bank/resources.py

# Download KaTeX and marked once into app/static/vendor/ (not committed).
vendor: $(STAMP)
$(STAMP):
	rm -rf $(VENDOR)
	mkdir -p $(VENDOR)/katex/fonts $(VENDOR)/marked
	tmp=$$(mktemp -d) && trap 'rm -rf "$$tmp"' EXIT && \
	curl -fsSL https://registry.npmjs.org/katex/-/katex-$(KATEX).tgz | tar -xz -C "$$tmp" && \
	cp "$$tmp"/package/dist/katex.min.css "$$tmp"/package/dist/katex.min.js \
	   "$$tmp"/package/dist/contrib/auto-render.min.js $(VENDOR)/katex/ && \
	cp "$$tmp"/package/dist/fonts/*.woff2 $(VENDOR)/katex/fonts/ && \
	rm -rf "$$tmp"/package && \
	curl -fsSL https://registry.npmjs.org/marked/-/marked-$(MARKED).tgz | tar -xz -C "$$tmp" && \
	cp "$$tmp"/package/marked.min.js $(VENDOR)/marked/
	touch $@

test:
	uv run --with sympy --with pytest python -m pytest -q

# Turn course/sources/ into Markdown under data/extract/ for the agent that builds the course:
# PDF via mutool, Word via pandoc, PowerPoint read directly (equations, charts, notes kept).
extract:
	uv run python tools/extract.py

# GCP grounding (grounding.toml): index course/sources/ in Agent Search, then answer every theory quiz
# question from it and list where the answer key disagrees. Writes data/grounding/; bills Agent Search.
ingest:
	uv run python tools/grounding.py ingest

audit:
	uv run --with sympy python tools/grounding.py audit
