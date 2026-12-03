#!/usr/bin/env python3
"""Refresh the profile README's GitHub statistics card."""

from __future__ import annotations

import html
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[2]
USERNAME = os.environ.get("GITHUB_USERNAME", "imvengence17")
API_ROOT = "https://api.github.com"
USER_AGENT = "github-profile-stats-updater"


class ContributionCalendar(HTMLParser):
    """Extract daily contribution counts from GitHub's public calendar."""

    def __init__(self) -> None:
        super().__init__()
        self.cells: dict[str, str] = {}
        self.tooltips: dict[str, str] = {}
        self._active_tooltip: tuple[str, list[str]] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "td" and attributes.get("data-date") and attributes.get("id"):
            self.cells[attributes["id"]] = attributes["data-date"] or ""
        elif tag == "tool-tip" and attributes.get("for"):
            self._active_tooltip = (attributes["for"] or "", [])

    def handle_data(self, data: str) -> None:
        if self._active_tooltip is not None:
            self._active_tooltip[1].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "tool-tip" and self._active_tooltip is not None:
            cell_id, text = self._active_tooltip
            self.tooltips[cell_id] = " ".join(" ".join(text).split())
            self._active_tooltip = None

    def daily_counts(self) -> dict[date, int]:
        counts: dict[date, int] = {}
        for cell_id, day in self.cells.items():
            tooltip = self.tooltips.get(cell_id, "")
            match = re.search(r"(\d+) contributions?", tooltip)
            counts[date.fromisoformat(day)] = int(match.group(1)) if match else 0
        return counts


def fetch(url: str, token: str | None = None, accept: str = "application/vnd.github+json") -> bytes:
    headers = {"Accept": accept, "User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, headers=headers)
    try:
        with urlopen(request, timeout=30) as response:
            return response.read()
    except (HTTPError, URLError) as error:
        raise RuntimeError(f"GitHub request failed for {url}: {error}") from error


def fetch_json(url: str, token: str | None = None) -> dict | list:
    return json.loads(fetch(url, token).decode("utf-8"))


def contribution_counts(created_at: str, today: date) -> dict[date, int]:
    start_year = date.fromisoformat(created_at[:10]).year
    counts: dict[date, int] = {}
    for year in range(start_year, today.year + 1):
        query = urlencode({"from": f"{year}-01-01", "to": f"{year}-12-31"})
        url = f"https://github.com/users/{quote(USERNAME)}/contributions?{query}"
        parser = ContributionCalendar()
        parser.feed(fetch(url, accept="text/html").decode("utf-8"))
        year_counts = parser.daily_counts()
        expected_days = 366 if date(year, 12, 31).timetuple().tm_yday == 366 else 365
        if len(year_counts) < expected_days - 2:
            raise RuntimeError(
                f"GitHub returned an incomplete contribution calendar for {year} "
                f"({len(year_counts)} days)."
            )
        counts.update(year_counts)
    return counts


def streaks(counts: dict[date, int], today: date) -> tuple[int, str, int, str]:
    current_date = today if counts.get(today, 0) else today - timedelta(days=1)
    current_day = current_date
    current = 0
    while counts.get(current_day, 0):
        current += 1
        current_day -= timedelta(days=1)

    longest = 0
    longest_start: date | None = None
    longest_end: date | None = None
    run = 0
    run_start: date | None = None
    previous: date | None = None
    for day in sorted(counts):
        if counts[day]:
            if run == 0 or previous != day - timedelta(days=1):
                run = 0
                run_start = day
            run += 1
            if run > longest:
                longest = run
                longest_start = run_start
                longest_end = day
        else:
            run = 0
            run_start = None
        previous = day

    current_text = f"{current_date.strftime('%b')} {current_date.day}"
    longest_text = ""
    if longest_start and longest_end:
        if longest_start.year == longest_end.year:
            if longest_start.month == longest_end.month:
                longest_text = (
                    f"{longest_start.strftime('%b')} {longest_start.day} - {longest_end.day}"
                )
            else:
                longest_text = (
                    f"{longest_start.strftime('%b')} {longest_start.day} - "
                    f"{longest_end.strftime('%b')} {longest_end.day}"
                )
        else:
            longest_text = (
                f"{longest_start.strftime('%b')} {longest_start.day} - "
                f"{longest_end.strftime('%b')} {longest_end.day}"
            )
    return current, current_text, longest, longest_text


def fetch_stats(token: str | None, today: date) -> dict[str, int | str]:
    user = fetch_json(f"{API_ROOT}/users/{quote(USERNAME)}", token)
    if not isinstance(user, dict):
        raise RuntimeError("GitHub returned an invalid user response.")

    repos: list[dict] = []
    page = 1
    while True:
        page_repos = fetch_json(
            f"{API_ROOT}/users/{quote(USERNAME)}/repos"
            f"?per_page=100&type=owner&page={page}",
            token,
        )
        if not isinstance(page_repos, list):
            raise RuntimeError("GitHub returned an invalid repositories response.")
        repos.extend(page_repos)
        if len(page_repos) < 100:
            break
        page += 1

    total_stars = sum(int(repo.get("stargazers_count", 0)) for repo in repos)
    cutoff = (today - timedelta(days=365)).isoformat()
    total_commits = commit_search(f"author:{USERNAME}", token)[0]
    _, contributed_repos = commit_search(
        f"author:{USERNAME} author-date:>={cutoff}", token, collect_repositories=True
    )

    stats: dict[str, int | str] = {
        "stars": total_stars,
        "commits": total_commits,
        "pull_requests": search_count(f"author:{USERNAME} is:pr", token),
        "issues": search_count(f"author:{USERNAME} is:issue", token),
        "contributed_repos": len(contributed_repos),
    }
    counts = contribution_counts(user["created_at"], today)
    current, current_date, longest, longest_dates = streaks(counts, today)
    stats.update(
        contributions=sum(counts.values()),
        current_streak=current,
        current_streak_date=current_date,
        longest_streak=longest,
        longest_streak_dates=longest_dates,
        created_at=date.fromisoformat(user["created_at"][:10]),
        refreshed_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    )
    return stats


def search_count(query: str, token: str | None) -> int:
    url = f"{API_ROOT}/search/issues?q={quote(query)}&per_page=1"
    result = fetch_json(url, token)
    if not isinstance(result, dict):
        raise RuntimeError(f"GitHub returned an invalid search response for {query}.")
    return int(result.get("total_count", 0))


def commit_search(
    query: str, token: str | None, collect_repositories: bool = False
) -> tuple[int, set[str]]:
    first_page = fetch_json(
        f"{API_ROOT}/search/commits?q={quote(query)}&per_page=100&page=1",
        token,
    )
    if not isinstance(first_page, dict):
        raise RuntimeError("GitHub returned an invalid commit search response.")
    total = int(first_page.get("total_count", 0))
    if collect_repositories and total > 1000:
        raise RuntimeError(
            "GitHub's commit search limit prevents an exact contributed-repository count."
        )

    repositories = {
        item["repository"]["full_name"]
        for item in first_page.get("items", [])
        if item.get("repository", {}).get("full_name")
    }
    if not collect_repositories:
        return total, repositories
    for page in range(2, (total + 99) // 100 + 1):
        result = fetch_json(
            f"{API_ROOT}/search/commits?q={quote(query)}&per_page=100&page={page}",
            token,
        )
        if not isinstance(result, dict):
            raise RuntimeError("GitHub returned an invalid commit search response.")
        repositories.update(
            item["repository"]["full_name"]
            for item in result.get("items", [])
            if item.get("repository", {}).get("full_name")
        )
    return total, repositories


def render_svg(stats: dict[str, int | str]) -> str:
    values = [
        ("Total Stars Earned:", stats["stars"]),
        ("Total Commits:", stats["commits"]),
        ("Total PRs:", stats["pull_requests"]),
        ("Total Issues:", stats["issues"]),
        ("Contributed to (last year):", stats["contributed_repos"]),
    ]
    rows = "\n".join(
        f'<text class="label" x="43" y="{64 + index * 26}">{html.escape(label)}</text>'
        f'<text class="value" x="242" y="{64 + index * 26}">{value}</text>'
        for index, (label, value) in enumerate(values)
    )
    created = stats["created_at"]
    created_text = f"{created.strftime('%b')} {created.day}, {created.year} - Present"
    current_unit = "day" if stats["current_streak"] == 1 else "days"
    longest_unit = "day" if stats["longest_streak"] == 1 else "days"
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="510" height="384" viewBox="0 0 510 384" role="img" aria-labelledby="title description">
  <title id="title">{html.escape(USERNAME)}'s GitHub statistics</title>
  <desc id="description">{stats['stars']} stars, {stats['commits']} commits, {stats['contributions']} contributions, current streak {stats['current_streak']} {current_unit}, longest streak {stats['longest_streak']} {longest_unit}.</desc>
  <style>
    text {{ font-family: Arial, Helvetica, sans-serif; }}
    .card {{ fill: #141321; }}
    .title {{ fill: #ff2f83; font-size: 18px; font-weight: 700; }}
    .label {{ fill: #9af9f4; font-size: 14px; font-weight: 700; }}
    .value {{ fill: #9af9f4; font-size: 14px; font-weight: 700; }}
    .big {{ fill: #ff2f83; font-size: 28px; font-weight: 700; }}
    .caption {{ fill: #ff2f83; font-size: 14px; }}
    .date {{ fill: #9af9f4; font-size: 13px; }}
  </style>
  <rect class="card" x="18" y="0" width="450" height="188" rx="5"/>
  <text class="title" x="43" y="30">{html.escape(USERNAME)}'s GitHub Stats</text>
  {rows}
  <circle cx="373" cy="105" r="40" fill="none" stroke="#382337" stroke-width="6"/>
  <circle cx="373" cy="105" r="40" fill="none" stroke="#ff2f83" stroke-width="6" stroke-linecap="round" stroke-dasharray="34 251" transform="rotate(-90 373 105)"/>
  <text x="373" y="111" text-anchor="middle" fill="#9af9f4" font-size="24" font-weight="700">{stats['contributed_repos']}</text>
  <text x="373" y="130" text-anchor="middle" fill="#9af9f4" font-size="8" font-weight="700">REPOS</text>

  <rect class="card" x="18" y="195" width="492" height="189" rx="5"/>
  <line x1="183" y1="222" x2="183" y2="367" stroke="#9a98a2" stroke-width="1.5"/>
  <line x1="348" y1="222" x2="348" y2="367" stroke="#9a98a2" stroke-width="1.5"/>

  <text class="big" x="100" y="276" text-anchor="middle">{stats['contributions']}</text>
  <text class="caption" x="100" y="310" text-anchor="middle">Total Contributions</text>
  <text class="date" x="100" y="342" text-anchor="middle">{created_text}</text>

  <circle cx="265" cy="267" r="40" fill="none" stroke="#ff2f83" stroke-width="5"/>
  <path d="M265 211 C261 218 258 222 260 228 C262 234 269 234 272 229 C275 224 271 218 265 211 Z" fill="#ff2f83"/>
  <text x="265" y="278" text-anchor="middle" fill="#ffd43b" font-size="28" font-weight="700">{stats['current_streak']}</text>
  <text x="265" y="335" text-anchor="middle" fill="#ffd43b" font-size="14" font-weight="700">Current Streak</text>
  <text class="date" x="265" y="360" text-anchor="middle">{stats['current_streak_date']}</text>

  <text class="big" x="430" y="276" text-anchor="middle">{stats['longest_streak']}</text>
  <text class="caption" x="430" y="310" text-anchor="middle">Longest Streak</text>
  <text class="date" x="430" y="342" text-anchor="middle">{stats['longest_streak_dates']}</text>
  <metadata>Last refreshed: {html.escape(str(stats['refreshed_at']))}</metadata>
</svg>
"""


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN")
    today = date.today()
    stats = fetch_stats(token, today)
    output = ROOT / "assets" / "github-stats.svg"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render_svg(stats), encoding="utf-8")
    print(f"Updated {output.relative_to(ROOT)}")
    print(
        f"Stars: {stats['stars']}; commits: {stats['commits']}; "
        f"contributions: {stats['contributions']}; "
        f"current streak: {stats['current_streak']}; "
        f"longest streak: {stats['longest_streak']}"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyError, TypeError, ValueError, RuntimeError) as error:
        print(f"Failed to update GitHub profile statistics: {error}", file=sys.stderr)
        sys.exit(1)
