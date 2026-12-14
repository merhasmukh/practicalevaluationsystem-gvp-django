"""AI Code Evaluation service supporting single GitHub files and multi-file repositories."""
from __future__ import annotations

import json
import re
import requests
from django.conf import settings

CODE_EXTENSIONS = {
    ".py", ".java", ".c", ".cpp", ".cc", ".h", ".hpp", ".js", ".ts", ".jsx", ".tsx",
    ".html", ".css", ".sql", ".go", ".rs", ".php", ".rb", ".kt", ".swift", ".cs",
    ".r", ".sh", ".json", ".xml", ".yaml", ".yml",
}
SKIP_DIRS = {"node_modules", "venv", ".venv", "__pycache__", ".git", "dist", "build", "target", ".idea", ".vscode"}


def _get_raw_github_url(github_url: str) -> str | None:
    u = (github_url or "").strip()
    if u.startswith("https://raw.githubusercontent.com/"):
        return u
    match = re.match(r"^https://github\.com/([^/]+)/([^/]+)/blob/([^/]+)/(.*)$", u)
    if match:
        user, repo, branch, path = match.groups()
        return f"https://raw.githubusercontent.com/{user}/{repo}/{branch}/{path}"
    return None


def fetch_github_repository_code(
    github_url: str,
    branch: str = "main",
    max_files: int = 12,
    max_chars_per_file: int = 3500,
    max_total_chars: int = 24000,
) -> str:
    """Fetch source code from either a single GitHub file URL or an entire GitHub repository."""
    u = (github_url or "").strip().rstrip("/")
    raw_url = _get_raw_github_url(u)
    if raw_url:
        try:
            resp = requests.get(raw_url, timeout=10)
            resp.raise_for_status()
            return f"=== File: {raw_url.rsplit('/', 1)[-1]} ===\n{resp.text[:max_total_chars]}"
        except Exception as exc:
            raise ValueError(f"Failed to fetch code from GitHub: {exc}")

    repo_match = re.match(r"^https://github\.com/([^/]+)/([^/]+)$", u)
    if not repo_match:
        raise ValueError("Invalid GitHub URL for AI analysis.")

    owner, repo = repo_match.groups()
    if repo.endswith(".git"):
        repo = repo[:-4]

    candidate_branches = [b for b in [branch.strip() if branch else "", "main", "master"] if b]
    seen_branches = list(dict.fromkeys(candidate_branches))

    tree_items = None
    active_branch = "main"
    for br in seen_branches:
        api_url = f"https://api.github.com/repos/{owner}/{repo}/git/trees/{br}?recursive=1"
        try:
            resp = requests.get(api_url, timeout=10, headers={"Accept": "application/vnd.github+json"})
            if resp.status_code == 200:
                tree_items = resp.json().get("tree", [])
                active_branch = br
                break
        except Exception:
            continue

    if not tree_items:
        raise ValueError(
            f"Could not read repository tree for {owner}/{repo} (checked branches: {', '.join(seen_branches)}). "
            "Ensure the repository is public and not empty."
        )

    selected_paths: list[str] = []
    for item in tree_items:
        if item.get("type") != "blob":
            continue
        path = item.get("path", "")
        parts = set(path.split("/"))
        if parts & SKIP_DIRS:
            continue
        lower = path.lower()
        if any(lower.endswith(ext) for ext in CODE_EXTENSIONS):
            selected_paths.append(path)
        if len(selected_paths) >= max_files:
            break

    if not selected_paths:
        raise ValueError("No supported source code files found in the GitHub repository.")

    chunks: list[str] = []
    total_chars = 0
    for path in selected_paths:
        raw = f"https://raw.githubusercontent.com/{owner}/{repo}/{active_branch}/{path}"
        try:
            r = requests.get(raw, timeout=8)
            if r.status_code != 200:
                continue
            snippet = r.text[:max_chars_per_file]
            block = f"=== File: {path} ===\n{snippet}\n"
            if total_chars + len(block) > max_total_chars:
                break
            chunks.append(block)
            total_chars += len(block)
        except Exception:
            continue

    if not chunks:
        raise ValueError("Failed to download source files from the GitHub repository.")
    return "\n".join(chunks)


def analyze_code_with_sarvam(practical_title: str, practical_desc: str, code_content: str) -> dict:
    api_key = getattr(settings, "SARVAM_API_KEY", "") or ""
    if not api_key:
        raise ValueError("SARVAM_API_KEY is not configured in environment variables.")
    try:
        from sarvamai import SarvamAI
    except ImportError:
        raise ValueError("The 'sarvamai' package is not installed.")

    client = SarvamAI(api_subscription_key=api_key)
    system_prompt = (
        "You are a strict but helpful computer science professor evaluating a student's practical submission.\n"
        "You will be given the Practical Title, Practical Description, and the Student's Code (single or multi-file).\n"
        "Provide your evaluation strictly as a JSON object with three keys:\n"
        "1. 'remarks': Concise summary of correctness, structure, and adherence to requirements (MAX 2 SENTENCES, addressed directly to the student).\n"
        "2. 'suggestions': Actionable advice for improving code quality, modularity, or edge-case handling (MAX 2 SENTENCES, addressed directly to the student).\n"
        "3. 'viva_questions': Array of 2 to 3 short, specific viva questions a professor could ask the student.\n"
        "Return raw JSON only without markdown fences."
    )
    user_prompt = (
        f"Practical Title: {practical_title}\n\n"
        f"Practical Description:\n{practical_desc}\n\n"
        f"Student's Code:\n{code_content}"
    )

    try:
        response = client.chat.completions(
            model="sarvam-105b",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        )
        output_text = response.choices[0].message.content.strip()
        if output_text.startswith("```json"):
            output_text = output_text[7:]
        if output_text.startswith("```"):
            output_text = output_text[3:]
        if output_text.endswith("```"):
            output_text = output_text[:-3]
        output_text = output_text.strip()
        match = re.search(r"(\{.*\})", output_text, re.DOTALL)
        if match:
            output_text = match.group(1)

        parsed = json.loads(output_text)
        remarks = parsed.get("remarks", "No remarks provided by AI.")
        if isinstance(remarks, list):
            remarks = " ".join(remarks)
        suggestions = parsed.get("suggestions", "No suggestions provided by AI.")
        if isinstance(suggestions, list):
            suggestions = "\n".join(f"• {s}" for s in suggestions)
        return {
            "remarks": remarks,
            "suggestions": suggestions,
            "viva_questions": parsed.get("viva_questions", []),
        }
    except Exception as exc:
        raise ValueError(f"Failed to analyze code with Sarvam AI: {exc}")
