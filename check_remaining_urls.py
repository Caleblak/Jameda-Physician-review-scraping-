#!/usr/bin/env python3
"""
Check which URLs from urls_final.txt have not been scraped yet (not in doctors.csv).
"""

import pandas as pd
import os

def load_urls_from_txt(txt_path: str) -> set:
    urls = set()
    with open(txt_path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            url = line.strip()
            if url:
                urls.add(url)
    return urls

def load_scraped_urls(csv_path: str) -> set:
    if not os.path.exists(csv_path):
        return set()
    df = pd.read_csv(csv_path)
    if 'url' not in df.columns:
        return set()
    return set(df['url'].dropna().astype(str))

def main():
    txt_file = "urls_final.txt"
    csv_file = "jameda_data_fast_fixed/doctors.csv"

    all_urls = load_urls_from_txt(txt_file)
    scraped_urls = load_scraped_urls(csv_file)

    remaining_urls = all_urls - scraped_urls

    print(f"Total URLs in {txt_file}: {len(all_urls)}")
    print(f"Scraped URLs in {csv_file}: {len(scraped_urls)}")
    print(f"Remaining URLs to scrape: {len(remaining_urls)}")

    if remaining_urls:
        print("\nRemaining URLs:")
        for url in sorted(remaining_urls):
            print(url)
    else:
        print("All URLs have been scraped!")

if __name__ == "__main__":
    main()