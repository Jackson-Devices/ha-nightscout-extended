"""Pinned, read-only acceptance verifier. Never execute candidate code in the review job."""

import ast
from hashlib import sha256
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools/qualification"), str(ROOT / ".github/scripts"), str(ROOT / "tools/quality")]
from eligibility import decision, digest, encode, expand, keys, meaningful, parse, require, verdict  # noqa: E402
from contract_junit import inventory  # noqa: E402
from merge_policy import REPO, REPO_ID, blocking_reviews, read_api, verify_jobs, verify_subject  # noqa: E402

STOCK = "9cd304f78a5c12401c9711cbd56d2a12eaca0632"
IMAGE = "sha256:868f024f0aaf746aa9c6f639b4add7a78b07bcf4382f9955c5af61d413cad989"
MANIFEST = "custom_components/nightscout_extended/manifest.json"
CARD = "custom_components/nightscout_extended/www/nightscout-glucose-card.js"
LEGACY = set(range(11, 21)) | {2, 3, 4, 5, 7}
RULES = {f"U-{n}" for n in range(1, 15)}
PROTECTED = (".github/", "tools/qualification/", "tools/quality/", "tests_parity/", "SECURITY.md",
             "CONTRIBUTING.md", "AGENTS.md", "ruff.toml", "pyproject.toml")
ROLE = {"OWNER", "MEMBER", "COLLABORATOR"}


def git(*args):
    return subprocess.check_output(["git", *args], timeout=60)


def paths(base, head):
    return set(git("diff", "--no-renames", "--name-only", "-z", base, head).decode().split("\0")) - {""}


def blob(sha, name):
    return git("show", f"{sha}:{name}")


def spec_files(number):
    return [f"acceptance/pr-{number}/{name}" for name in ("contract.json", "oracle.py")]


def enforce_history(doc):
    """Frozen review-derived minima. Adding axes is fine. Dropping a required row is not."""
    baseline = parse((ROOT / ".github/scripts/acceptance_minima.json").read_bytes())
    require(set(baseline) == {str(n) for n in LEGACY - {20}}, "incomplete historical register")
    entry = baseline.get(str(doc["pr"]))
    if not entry:
        return
    criteria = doc["criteria"]
    require(len(criteria) >= len(entry["minimum"]), "not all historical criteria accounted for")
    for old, ac in zip(entry["minimum"], criteria):
        require(old["id"] == ac["id"] and ac["claim"].startswith(old["requirement"]),
                "missing historical requirement " + old["id"])
        for axis, domain in old["axes"].items():
            observed = set(map(encode, ac["axes"].get(axis, [])))
            require(set(map(encode, domain)) <= observed, f"{old['id']} missing required values for {axis}")


def owner_decision(pr, spec_hash, api):
    entry = parse((ROOT / ".github/scripts/acceptance_minima.json").read_bytes()).get(str(pr["number"]), {})
    if "decision" not in entry:
        return
    comments = api(f"issues/{pr['number']}/comments?per_page=100", paginate=True)
    expected = f"OWNER-v2 {spec_hash} {entry['decision']}"
    require(any(c["author_association"] == "OWNER" and c["user"]["type"] == "User"
                and c["body"].strip() == expected for c in comments), "missing owner decision on the frozen contract")


def contract(pr, check_base=True):
    require(type(pr["number"]) is int and pr["number"] > 0, "invalid PR number")
    files = spec_files(pr["number"])
    head = pr["head"]["sha"]
    tree = git("ls-tree", "-r", "--name-only", head, "--", f"acceptance/pr-{pr['number']}/").decode().splitlines()
    require(sorted(tree) == files, "missing contract.json or oracle.py, or undeclared inputs under acceptance/pr-N/")
    raw, oracle = (blob(head, path) for path in files)
    require(len(raw) <= 2_000_000 and len(oracle) <= 500_000, "oversized specification")
    doc = parse(raw)
    fields = "pr target base stock image paths rollback assertions criteria universal mutation"
    for optional in ("native_regressions", "assertion_corrections", "required_junit"):
        if optional in doc:
            fields += " " + optional
    keys(doc, fields)
    require(type(doc["pr"]) is int and doc["pr"] == pr["number"]
            and doc["target"] == pr["base"]["ref"]
            and (not check_base or doc["base"] == pr["base"]["sha"]),
            "wrong PR, target or base")
    require(doc["stock"] == STOCK and doc["image"] == IMAGE, "wrong parity pins")
    require(meaningful(doc["rollback"]) and meaningful(doc["assertions"]), "rollback and assertion register required")
    if "required_junit" in doc:
        inventory(doc["required_junit"])
    expected = expand(doc["criteria"])
    enforce_history(doc)
    spec_hash = digest([REPO_ID, sha256(raw).hexdigest(), sha256(oracle).hexdigest()])
    return doc, expected, spec_hash


def native_regression_scope(doc, changed, head):
    """Permit frozen, new test modules, never existing harness edits.

    The independent READY/DONE reviews bind the complete new module bytes via
    the contract digest. This does not make execution of candidate tests trusted.
    """
    declared = doc.get("native_regressions", {})
    require(type(declared) is dict, "invalid native regression register")
    native = {p for p in changed if p.startswith("tests_parity/")}
    require(set(declared) == native, "native regression scope must be exact")
    for path, expected in declared.items():
        require(re.fullmatch(r"tests_parity/test_[a-z0-9_]+[.]py", path) is not None,
                "native regression must be a new flat test module")
        require(type(expected) is str and re.fullmatch(r"[a-f0-9]{64}", expected) is not None,
                "native regression digest must be SHA256")
        require(not git("ls-tree", "-r", "--name-only", doc["base"], "--", path).strip(),
                "existing native tests and harness must not change")
        tree = git("ls-tree", head, "--", path).decode().split()
        require(len(tree) == 4 and tree[:2] == ["100644", "blob"] and tree[3] == path,
                "native regression must be a regular file")
        require(sha256(blob(head, path)).hexdigest() == expected,
                "native regression does not match frozen bytes")
    return native


def direction_assertion(before, after):
    """Allow a case-only correction to an expected direction, not the actual."""
    def parsed(line):
        require(type(line) is str and "\n" not in line and "\r" not in line,
                "assertion correction must be one line")
        try:
            module = ast.parse(line.lstrip())
        except SyntaxError as exc:
            raise ValueError("invalid assertion correction") from exc
        require(len(module.body) == 1 and isinstance(module.body[0], ast.Assert),
                "expected single assert")
        result = module.body[0]
        require(result.msg is None and isinstance(result.test, ast.Compare)
                and len(result.test.ops) == 1 and isinstance(result.test.ops[0], ast.Eq),
                "expected equality assertion")
        return result.test

    original, revised = parsed(before), parsed(after)
    require(ast.dump(original.left) == ast.dump(revised.left), "assertion actual changed")
    directions = {"tripleup", "doubleup", "singleup", "fortyfiveup", "flat",
                  "fortyfivedown", "singledown", "doubledown", "tripledown",
                  "not computable", "rate out of range", "none"}
    def normalise(node):
        if isinstance(node, ast.Constant) and type(node.value) is str and node.value.lower() in directions:
            node.value = node.value.lower()
        elif isinstance(node, ast.Tuple):
            for value in node.elts:
                normalise(value)
        return ast.dump(node)
    old, new = original.comparators[0], revised.comparators[0]
    require(ast.dump(old) != ast.dump(new) and normalise(old) == normalise(new),
            "expected direction spelling correction only")


def assertion_register(doc, changed, head):
    corrections = doc.get("assertion_corrections", [])
    require(type(corrections) is list, "invalid assertion correction register")
    verified = {}
    for row in corrections:
        keys(row, "path before after source")
        path, before, after = row["path"], row["before"], row["after"]
        require(type(path) is str and path in changed
                and re.fullmatch(r"tests/test_[a-z0-9_]+[.]py", path),
                "assertion correction must target an existing standalone test module")
        require(type(row["source"]) is str and re.fullmatch(
            rf"https://github[.]com/nightscout/cgm-remote-monitor/blob/{STOCK}/[A-Za-z0-9_./-]+#L[0-9]+(?:-L[0-9]+)?",
            row["source"]), "assertion correction requires pinned stock line")
        direction_assertion(before, after)
        require(before not in verified.setdefault(path, {}), "duplicate assertion correction")
        base_lines = blob(doc["base"], path).decode().splitlines()
        head_lines = blob(head, path).decode().splitlines()
        require(base_lines.count(before) == 1 and head_lines.count(before) == 0
                and head_lines.count(after) == 1 and base_lines.count(after) == 0,
                "assertion correction not uniquely applied")
        verified[path][before] = after
    return verified


def scope(doc, changed, head):
    allowed = doc["paths"]
    require(type(allowed) is list and len(allowed) == len(set(allowed)) and set(allowed) == changed,
            "scope mismatch including additions, deletions or either side of renames")
    require(set(spec_files(doc["pr"])) <= changed and all(
        re.fullmatch(r"[0-9A-Za-z_.][0-9A-Za-z_./-]*", p) and ".." not in p.split("/") for p in changed),
        "invalid paths or changed specification missing")
    require(not any(p.startswith(".trusted-v2/") or p == ".trusted-v2" for p in changed),
            "reserved verifier checkout path")
    require(not any(p.startswith("acceptance/") and p not in spec_files(doc["pr"]) for p in changed),
            "foreign contract change")
    product = any(p.startswith("custom_components/") for p in changed)
    require("tests_parity/exceptions.json" not in changed, "exception changes require separate owner governance")
    if product:
        native = native_regression_scope(doc, changed, head)
        require(not any(p.startswith(PROTECTED) for p in changed - native),
                "product and policy edits must be separate")
        require({"CHANGELOG.md", "README.md", MANIFEST} <= changed, "missing product release metadata")
        revision = parse(blob(head, MANIFEST))["version"]
        require(revision and revision != parse(blob(doc["base"], MANIFEST))["version"], "version unchanged")
        if CARD in changed:
            require(f'const CARD_VERSION = "{revision}"' in blob(head, CARD).decode(), "card version mismatch")
    else:
        require("native_regressions" not in doc, "native regression register is product-only")
        require("assertion_corrections" not in doc, "assertion correction register is product-only")
    corrections = assertion_register(doc, changed, head)
    if product and (native or corrections):
        cases = inventory(doc.get("required_junit", {}))
        for path in native:
            module = Path(path).stem
            for profile in ("mgdl-default", "mgdl-custom", "mmol-custom"):
                require(any(cls.split(".")[-1] == module for cls, _ in cases[profile]),
                        "missing new native module JUnit inventory for " + profile)
        for path in corrections:
            module = Path(path).stem
            require(any(cls.split(".")[-1] == module for cls, _ in cases["api"]),
                    "missing assertion correction API JUnit inventory")
    for path in changed:
        if path.startswith(("tests/", "tests_ha/", "tests_js/", "tests_parity/")):
            diff = git("diff", "--no-renames", "--unified=0", doc["base"], head, "--", path).decode()
            expected = corrections.get(path, {})
            lines = diff.splitlines()
            # Require replacement in the same zero-context hunk, not deletion
            # from one test and insertion into another.
            for before, after in expected.items():
                require(any(lines[i:i + 2] == ["-" + before, "+" + after]
                            for i in range(len(lines) - 1)), "assertion correction not adjacent in diff")
            for line in lines:
                if line.startswith("-") and not line.startswith("--- "):
                    require(line[1:] in expected or not re.search(r"assert|expect\(|\btest[_ (]", line),
                            "removed test or assertion")
                if line.startswith("+"):
                    require(not re.search(r"\b(skip|skipif|xfail|todo|only)\b", line, re.I), "new test exclusion")
    mutation = doc["mutation"]
    keys(mutation, "path before after test")
    require(mutation["path"] in changed and mutation["path"] not in spec_files(doc["pr"])
            and (not product or mutation["path"].startswith("custom_components/"))
            and all(type(mutation[k]) is str and mutation[k] for k in ("before", "after"))
            and mutation["before"] != mutation["after"], "mutation must change an in-scope implementation file")
    return True


def run_cases(doc, expected, head):
    """Fresh archive per run. The oracle receives inputs only. Never pass a GitHub token."""
    mutation = doc["mutation"]
    require(mutation["test"] in expected, "mutation names an unknown test")
    records = []
    for phase in ("baseline", "mutation", "restored"):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            with tempfile.TemporaryFile() as archive:
                subprocess.run(["git", "archive", "--format=tar", head], stdout=archive, check=True)
                archive.seek(0)
                with tarfile.open(fileobj=archive) as tar:
                    tar.extractall(root, filter="data")
            if phase == "mutation":
                path = root / mutation["path"]
                require(path.resolve().is_relative_to(root.resolve()) and not path.is_symlink(),
                        "invalid mutation target")
                data = path.read_bytes()
                before = mutation["before"].encode()
                require(data.count(before) == 1, "mutation must match once")
                path.write_bytes(data.replace(before, mutation["after"].encode()))
            inputs = [{"test": name, "inputs": case["inputs"]} for name, case in expected.items()]
            env = {"PATH": os.defpath, "TZ": "UTC", "HOME": str(root), "TMPDIR": str(root)}
            if os.name == "nt":
                env.update(SystemRoot=os.environ["SystemRoot"], TEMP=str(root), TMP=str(root))
            result = subprocess.run(
                [sys.executable, "-I", "-B", spec_files(doc["pr"])[1]], input=encode(inputs), cwd=root,
                capture_output=True, timeout=120, env=env,
            )
            require(result.returncode == 0 and len(result.stdout) <= 4_000_000, f"{phase} oracle failed")
            rows = parse(result.stdout)
            outcome, failing = verdict(expected, rows)
            if phase == "mutation":
                require(outcome == "FAIL" and mutation["test"] in failing,
                        "mutation survived or control was incomplete")
            else:
                require(outcome == "PASS", f"{phase} {outcome} {failing}")
            records.append([phase, digest(sorted(rows, key=lambda row: row["test"]))])
            print(f"{phase}: {len(rows)} observations, {outcome}, digest {records[-1][1]}")
    require(records[0][1] == records[2][1], "restoration differs")
    return digest([head, records])


def sections(body):
    result = {}
    current = None
    for line in re.sub(r"<!--.*?-->", "", body, flags=re.S).splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            require(current not in result, "duplicate heading")
            result[current] = []
        elif current and line.strip():
            result[current].append(line.strip())
    return result


def render(doc, head, spec_hash, run_id, summary):
    """Render only from a frozen contract. Never edit a remote description."""
    url = f"https://github.com/{REPO}/actions/runs/{run_id}"
    u = doc["universal"]
    blocks = {
        "Summary": [summary],
        "Parity reference (U-3)": [f"Nightscout {STOCK} {IMAGE}"],
        "Nightscout behaviour this PR reproduces (DoR-2)": [f"- {a['id']} {a['oracle']}" for a in doc["criteria"]],
        "Scope (U-7)": [f"- {p}" for p in sorted(doc["paths"])],
        "Acceptance criteria": [f"- [x] {a['id']} {a['claim']} {url}" for a in doc["criteria"]],
        "Universal rules": [
            f"- [x] {name} {u[name]['ac']} {u[name]['reason']}" for name in (f"U-{i}" for i in range(1, 15))
        ],
        "Changed test assertions (U-6)": [doc["assertions"]],
        "Exception register (U-8)": ["No new exceptions."],
        f"Verification at head {head}": [f"contract {spec_hash}", url, doc["rollback"]],
    }
    return "\n\n".join("## " + title + "\n\n" + "\n".join(lines) for title, lines in blocks.items())


def check_body(doc, pr, spec_hash, run_id):
    body = pr["body"] or ""
    parts = sections(body)
    head = pr["head"]["sha"]
    require(meaningful(" ".join(parts.get("Summary", []))), "missing summary")
    parity = " ".join(parts.get("Parity reference (U-3)", []))
    require(STOCK in parity and IMAGE in parity, "missing parity pins")
    require(parts.get("Scope (U-7)") == [f"- {p}" for p in sorted(doc["paths"])], "incorrect scope register")
    require(parts.get("Changed test assertions (U-6)") == [doc["assertions"]], "incorrect assertion register")
    require(parts.get("Exception register (U-8)") == ["No new exceptions."], "unapproved exception")
    require(parts.get("Nightscout behaviour this PR reproduces (DoR-2)") ==
            [f"- {ac['id']} {ac['oracle']}" for ac in doc["criteria"]], "oracle register mismatch")
    require(not any(p.startswith("custom_components/") for p in doc["paths"]) or all(
        re.search(r"github\.com/nightscout/cgm-remote-monitor/blob/" + STOCK + r"/[^\s]+#L[1-9]\d*", ac["oracle"])
        for ac in doc["criteria"]), "runtime behaviour needs stock line citations")
    require(set(doc["universal"]) == RULES, "missing universal obligations")
    acs = {ac["id"] for ac in doc["criteria"]}
    lines = []
    for n in range(1, 15):
        name = f"U-{n}"
        item = doc["universal"][name]
        keys(item, "ac reason")
        require(item["ac"] in acs and meaningful(item["reason"]), "unmapped universal obligation")
        lines.append(f"- [x] {name} {item['ac']} {item['reason']}")
    require(parts.get("Universal rules") == lines, "unticked or incorrect obligations")
    url = f"https://github.com/{REPO}/actions/runs/{run_id}"
    criteria = [f"- [x] {ac['id']} {ac['claim']} {url}" for ac in doc["criteria"]]
    require(parts.get("Acceptance criteria") == criteria, "missing, unticked or mismatched AC or run")
    require(parts.get(f"Verification at head {head}") == [f"contract {spec_hash}", url, doc["rollback"]],
            "stale or missing verification")
    require(len(parts) == 9, "unexpected headings")
    return True


def live_validation(pr, api=read_api):
    head = pr["head"]["sha"]
    runs = api(f"actions/workflows/validate.yml/runs?event=pull_request&head_sha={head}&per_page=100")
    require(0 < runs["total_count"] == len(runs["workflow_runs"]), "missing or truncated run list")
    run = max(runs["workflow_runs"], key=lambda item: item["run_number"])
    require(run["status"] == "completed" and run["conclusion"] == "success" and run["event"] == "pull_request"
            and run["head_sha"] == head and run["path"] == ".github/workflows/validate.yml"
            and run["repository"]["id"] == REPO_ID, "latest Validate unsuccessful or wrong origin")
    require(any(row["number"] == pr["number"] and row["base"]["sha"] == pr["base"]["sha"]
                and row["head"]["sha"] == head for row in run["pull_requests"]), "wrong Validate subject")
    rid, attempt = run["id"], run["run_attempt"]
    jobs = api(f"actions/runs/{rid}/attempts/{attempt}/jobs?per_page=100")
    gate = [job for job in jobs["jobs"] if job["name"] == "merge-policy-v1"]
    require(len(gate) == 1 and gate[0]["conclusion"] == "success" and gate[0]["head_sha"] == head
            and gate[0]["run_id"] == rid and gate[0]["run_attempt"] == attempt, "missing v1 proof")
    verify_jobs(jobs, rid, attempt, head, True)
    scans = api(f"commits/{head}/check-runs?check_name=CodeQL&per_page=100")
    require(scans["total_count"] == len(scans["check_runs"]) == 1, "missing or ambiguous CodeQL result")
    scan = scans["check_runs"][0]
    require(scan["head_sha"] == head and scan["name"] == "CodeQL" and scan["conclusion"] == "success"
            and scan["app"]["id"] == 57789 and scan["app"]["slug"] == "github-advanced-security"
            and scan["output"]["title"] == "No new alerts in code changed by this pull request",
            "new or unverified alerts")
    return rid, attempt


def authorisations(pr, reviews, contract_hash, evidence_hash, ready_commit):
    head = pr["head"]["sha"]
    require(blocking_reviews(reviews, head) == ([], []), "blocking review")
    trusted = [r for r in reviews if r["author_association"] in ROLE and r["user"]["type"] == "User"
               and r["user"]["id"] != pr["user"]["id"]]
    ready = None
    approvals = {}
    for review in trusted:
        text = (review["body"] or "").strip()
        if review["state"] == "COMMENTED" and text == f"READY-v2 {contract_hash}":
            if ready_commit(review["commit_id"]):
                ready = review
                approvals.clear()
        if review["state"] == "APPROVED" and review["commit_id"] == head and ready:
            approvals[review["user"]["id"]] = (
                text == f"DONE-v2 {evidence_hash}" and review["submitted_at"] > ready["submitted_at"])
    return ready is not None, any(approvals.values())


def installed(target, api=read_api):
    rulesets = api("rulesets?per_page=100")
    for filename in ("merge-policy-v1.json", "acceptance-v2.json"):
        expected = parse((ROOT / ".github/rulesets" / filename).read_bytes())
        matches = [r for r in rulesets if r["name"] == expected["name"] and r["source"] == REPO]
        require(len(matches) == 1, "live repository rule missing or ambiguous: " + expected["name"])
        live = api(f"rulesets/{int(matches[0]['id'])}")
        require(live["target"] == "branch" and live["enforcement"] == "active"
                and live["source"] == REPO and live["source_type"] == "Repository"
                and not live.get("bypass_actors"), "inactive, unobservable or bypassable rule")
        refs = live["conditions"]["ref_name"]
        require(not refs["exclude"] and target in refs["include"], "unprotected destination")
        actual = {r["type"]: r["parameters"] for r in live["rules"] if "parameters" in r}
        for rule in expected["rules"]:
            values = actual[rule["type"]]
            for key, value in rule["parameters"].items():
                if key == "required_status_checks":
                    require(all(item in values[key] for item in value), "required check or source app missing")
                elif key != "allowed_merge_methods":
                    require(values[key] == value, "wrong repository rule: " + key)


def review(pr, doc, spec_hash, proof, api=read_api):
    number, head, base = pr["number"], pr["head"]["sha"], pr["base"]["sha"]
    require(re.fullmatch("[0-9a-f]{64}", proof), "missing case digest")
    owner_decision(pr, spec_hash, api)
    run_id, attempt = live_validation(pr, api)
    body_ok = check_body(doc, pr, spec_hash, run_id)
    subject = [REPO_ID, number, base, head, git("rev-parse", "HEAD^{tree}").decode().strip(),
               spec_hash, digest(pr["body"]), run_id, attempt, proof]
    evidence_hash = digest(subject)
    print(f"Reviewed evidence must match DONE-v2 {evidence_hash}")

    def ready_commit(sha):
        if not re.fullmatch("[0-9a-f]{40}", sha):
            return False
        if subprocess.run(["git", "merge-base", "--is-ancestor", sha, head]).returncode:
            return False
        files = set(spec_files(number))
        if paths(sha, head) & files:
            return False
        # Existing PRs must freeze their complete candidate and requalify it.
        # No subsequent production edits qualify on that historical declaration.
        return paths(base, sha) == files or (number in LEGACY and sha == head)

    reviews = api(f"pulls/{number}/reviews?per_page=100", paginate=True)
    ready, independent = authorisations(pr, reviews, spec_hash, evidence_hash, ready_commit)
    approved = decision(dict(R=ready, S=scope(doc, paths(base, head), head), C=bool(proof),
                             V=bool(run_id and attempt), I=independent, U=body_ok))
    installed("~DEFAULT_BRANCH" if doc["target"] == "main" else "refs/heads/" + doc["target"], api)
    require(approved[0] == "ELIGIBLE", f"held for {approved[1]}")
    live = api(f"pulls/{number}")
    require((live["state"], live["head"]["sha"], live["base"]["sha"], live["base"]["ref"], live["body"]) ==
            ("open", head, base, doc["target"], pr["body"]), "PR changed during verification")
    print("ELIGIBLE at the tested head. Landing requires a separate destination check.")


def check_landing(number, api=read_api):
    """Verify the resulting tree as well as reachability, including squash/rebase merges."""
    from eligibility import landed
    pr = api(f"pulls/{number}")
    require(pr["merged"] and pr["merged_at"] and pr["base"]["repo"]["id"] == REPO_ID, "no merge record")
    doc, _, _ = contract(pr, check_base=False)
    target = doc["target"]
    require(target == pr["base"]["ref"], "wrong destination")
    merged, head = pr["merge_commit_sha"], pr["head"]["sha"]
    live = api("git/ref/heads/" + target)["object"]["sha"]
    require(all(re.fullmatch("[0-9a-f]{40}", x) for x in (merged, head, live)), "invalid merge identity")
    require(subprocess.run(["git", "merge-base", "--is-ancestor", merged, live]).returncode == 0,
            "result not on destination")
    require(git("rev-parse", f"{head}^{{tree}}") == git("rev-parse", f"{merged}^{{tree}}"),
            "merged content differs from tested head")
    present = not paths(merged, live).intersection(doc["paths"])
    require(landed(pr, target, {merged}, present), "merged files since changed or reverted")
    print(f"Verified PR #{number} on {target} at {merged}, still present at {live}.")


def main():
    if len(sys.argv) == 5 and sys.argv[1] == "render":
        head = git("rev-parse", "HEAD").decode().strip()
        doc_path = spec_files(int(sys.argv[2]))[0]
        doc = parse(blob(head, doc_path))
        pr = {"number": int(sys.argv[2]), "head": {"sha": head}, "base": {"ref": doc["target"], "sha": doc["base"]}}
        doc, _, spec_hash = contract(pr)
        print(render(doc, head, spec_hash, int(sys.argv[3]), sys.argv[4]))
        return
    env = os.environ
    require(env["GITHUB_REPOSITORY"] == REPO and int(env["GITHUB_REPOSITORY_ID"]) == REPO_ID, "wrong repository")
    if sys.argv[1:] == ["landing"]:
        check_landing(int(env["PR_NUMBER"]))
        return
    event = parse(Path(env["GITHUB_EVENT_PATH"]).read_bytes())
    pr = event["pull_request"]
    require(git("rev-parse", "HEAD").decode().strip() == env["GITHUB_SHA"], "wrong checkout")
    parents = git("show", "-s", "--format=%P", "HEAD").decode().split()
    targets = parse((ROOT / ".github/rulesets/acceptance-v2.json").read_bytes())["conditions"]["ref_name"]["include"]
    verify_subject(event, pr, parents, targets)
    doc, expected, spec_hash = contract(pr)
    head = pr["head"]["sha"]
    require(git("rev-parse", "HEAD^{tree}") == git("rev-parse", f"{head}^{{tree}}"), "update head with base first")
    scope(doc, paths(doc["base"], head), head)
    print(f"Contract requires independent READY-v2 {spec_hash}")
    if sys.argv[1:] == ["cases"]:
        proof = run_cases(doc, expected, head)
        with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print(f"proof={proof}", file=output)
    elif sys.argv[1:] == ["review"]:
        review(pr, doc, spec_hash, env["CASE_PROOF"])
    else:
        raise ValueError("unknown verification mode")


if __name__ == "__main__":
    main()
