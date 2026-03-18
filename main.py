"""
ZenDriver Scraper Microservice
Scrapes JS-heavy sites (Facebook Marketplace, Nextdoor, Thumbtack) using zendriver.
Exposes POST /scrape → array of raw posts in CashGrabber schema.
"""

import os
import asyncio
import hashlib
import time
import random
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import zendriver as zd

app = FastAPI(title="ZenDriver Scraper Service")


class ScrapeTarget(BaseModel):
    platform: str  # facebook_marketplace | nextdoor | thumbtack
    query: str
    category: str  # coding | drone | repair


class ScrapeRequest(BaseModel):
    targets: List[ScrapeTarget]


class Post(BaseModel):
    post_id: str
    title: str
    description: str
    url: str
    category: str
    source: str
    posted_at: Optional[str] = None
    raw_post: str


def make_post_id(platform: str, content: str) -> str:
    h = hashlib.md5(content.encode()).hexdigest()[:16]
    return f"{platform}-{h}"


async def scrape_facebook_marketplace(browser, query: str, category: str) -> List[Post]:
    """Scrape Facebook Marketplace search results."""
    posts = []
    try:
        page = await browser.get(
            f"https://www.facebook.com/marketplace/houston/search?query={query.replace(' ', '+')}"
        )
        await asyncio.sleep(random.uniform(3, 5))

        # Wait for listing items
        items = await page.query_selector_all('[data-testid="marketplace-feed-item"]')
        if not items:
            # Try alternate selectors
            items = await page.query_selector_all('div[class*="x1lliihq"]')

        for item in items[:10]:
            try:
                title_el = await item.query_selector('span[class*="x193iq5w"]')
                title = await title_el.get_attribute('innerText') if title_el else ''
                if not title:
                    title = await item.get_attribute('innerText') or ''
                    title = title.strip()[:120]

                link_el = await item.query_selector('a')
                url = ''
                if link_el:
                    url = await link_el.get_attribute('href') or ''
                    if url.startswith('/'):
                        url = f"https://www.facebook.com{url}"

                if not title:
                    continue

                raw = f"{title}\n\nQuery: {query}"
                posts.append(Post(
                    post_id=make_post_id('facebook_marketplace', raw),
                    title=title,
                    description=f"Facebook Marketplace listing for: {query}",
                    url=url,
                    category=category,
                    source='facebook_marketplace',
                    posted_at=datetime.now(timezone.utc).isoformat(),
                    raw_post=raw,
                ))
            except Exception:
                continue
    except Exception as e:
        print(f"Facebook Marketplace error for '{query}': {e}")
    return posts


async def scrape_nextdoor(browser, query: str, category: str) -> List[Post]:
    """Scrape Nextdoor search results."""
    posts = []
    try:
        page = await browser.get(
            f"https://nextdoor.com/search/posts/?query={query.replace(' ', '+')}"
        )
        await asyncio.sleep(random.uniform(3, 5))

        items = await page.query_selector_all('[data-testid="post-card"]')
        if not items:
            items = await page.query_selector_all('div[class*="post-card"]')

        for item in items[:10]:
            try:
                text = await item.get_attribute('innerText') or ''
                text = text.strip()[:300]
                if not text:
                    continue

                link_el = await item.query_selector('a')
                url = ''
                if link_el:
                    href = await link_el.get_attribute('href') or ''
                    if href.startswith('/'):
                        url = f"https://nextdoor.com{href}"

                title = text.split('\n')[0][:120] if text else query
                posts.append(Post(
                    post_id=make_post_id('nextdoor', text),
                    title=title,
                    description=text,
                    url=url,
                    category=category,
                    source='nextdoor',
                    posted_at=datetime.now(timezone.utc).isoformat(),
                    raw_post=text,
                ))
            except Exception:
                continue
    except Exception as e:
        print(f"Nextdoor error for '{query}': {e}")
    return posts


async def scrape_thumbtack(browser, query: str, category: str) -> List[Post]:
    """Scrape Thumbtack search results."""
    posts = []
    try:
        page = await browser.get(
            f"https://www.thumbtack.com/search/services/near/houston-tx?q={query.replace(' ', '+')}"
        )
        await asyncio.sleep(random.uniform(3, 5))

        items = await page.query_selector_all('[data-test="pro-card"]')
        if not items:
            items = await page.query_selector_all('div[class*="sc-"]')

        for item in items[:8]:
            try:
                text = await item.get_attribute('innerText') or ''
                text = text.strip()[:300]
                if not text:
                    continue

                link_el = await item.query_selector('a')
                url = ''
                if link_el:
                    href = await link_el.get_attribute('href') or ''
                    if href.startswith('/'):
                        url = f"https://www.thumbtack.com{href}"

                title = text.split('\n')[0][:120] if text else query
                posts.append(Post(
                    post_id=make_post_id('thumbtack', text),
                    title=title,
                    description=text,
                    url=url,
                    category=category,
                    source='thumbtack',
                    posted_at=datetime.now(timezone.utc).isoformat(),
                    raw_post=f"Thumbtack search result for '{query}':\n\n{text}",
                ))
            except Exception:
                continue
    except Exception as e:
        print(f"Thumbtack error for '{query}': {e}")
    return posts


SCRAPERS = {
    'facebook_marketplace': scrape_facebook_marketplace,
    'nextdoor': scrape_nextdoor,
    'thumbtack': scrape_thumbtack,
}


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/scrape", response_model=List[Post])
async def scrape(request: ScrapeRequest):
    if not request.targets:
        return []

    all_posts: List[Post] = []

    browser = await zd.start(
        headless=True,
        browser_args=[
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-blink-features=AutomationControlled",
        ],
    )

    try:
        for target in request.targets:
            scraper_fn = SCRAPERS.get(target.platform)
            if not scraper_fn:
                print(f"Unknown platform: {target.platform}")
                continue

            posts = await scraper_fn(browser, target.query, target.category)
            all_posts.extend(posts)

            # Polite delay between targets
            await asyncio.sleep(random.uniform(1.5, 3))
    finally:
        await browser.stop()

    # Deduplicate by post_id
    seen = set()
    deduped = []
    for p in all_posts:
        if p.post_id not in seen:
            seen.add(p.post_id)
            deduped.append(p)

    return deduped


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("main:app", host="0.0.0.0", port=port, log_level="info")
