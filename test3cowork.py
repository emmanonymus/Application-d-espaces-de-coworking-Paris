import re
import time
from typing import Dict, Optional, List

import requests
import pandas as pd
from pyquery import PyQuery as pq
from geopy.geocoders import Nominatim
from geopy.exc import GeocoderTimedOut, GeocoderServiceError
import folium
from streamlit_folium import st_folium
import streamlit as st


BASE_URL = "https://www.leportagesalarial.com/coworking/"
OUTPUT_XLSX = "espace_coworking.xlsx"
OUTPUT_MAP = "carte_coworking_paris.html"


# ─────────────────────────────────────────────
# Scraping helpers
# ─────────────────────────────────────────────

def fetch(url: str, timeout: int = 20) -> str:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
        )
    }
    r = requests.get(url, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r.text


def normalize_whitespace(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def absolute_url(href: str) -> str:
    if not href:
        return ""
    if href.startswith("http"):
        return href
    return requests.compat.urljoin(BASE_URL, href)


def extract_idf_coworkings() -> pd.DataFrame:
    html = fetch(BASE_URL)
    d = pq(html)

    heading = None
    for el in d("h3, h2").items():
        t = normalize_whitespace(el.text()).lower()
        if "coworking" in t and "île de france" in t:
            heading = el
            break

    if heading is None:
        raise RuntimeError("Impossible de trouver la section 'Coworking Paris - Ile de France'.")

    ul = heading.next("ul")
    if not ul or ul.length == 0:
        ul = heading.parents().nextAll("ul").eq(0)

    rows = []
    for a in ul("a").items():
        name = normalize_whitespace(a.text())
        url = absolute_url(a.attr("href"))
        if name and url:
            rows.append({"name": name, "url": url})

    df = pd.DataFrame(rows).drop_duplicates(subset=["url"]).reset_index(drop=True)
    return df


def is_paris_coworking(name: str, url: str) -> bool:
    s = (name or "") + " " + (url or "")
    s_low = s.lower()
    if "paris" in s_low:
        return True
    if re.search(r"\(75\d{3}\)", s):
        return True
    return False


def get_meta(doc: pq, name: Optional[str] = None, prop: Optional[str] = None) -> str:
    if name:
        v = doc(f'head meta[name="{name}"]').attr("content")
        if v:
            return normalize_whitespace(v)
    if prop:
        v = doc(f'head meta[property="{prop}"]').attr("content")
        if v:
            return normalize_whitespace(v)
    return ""


def extract_main_image(doc: pq) -> str:
    og = get_meta(doc, prop="og:image")
    if og:
        return og
    img = (
        doc(".entry-content img").eq(0).attr("src")
        or doc(".entry-content img").eq(0).attr("data-src")
        or doc("article img").eq(0).attr("src")
    )
    return absolute_url(img) if img else ""


def main_content(doc: pq) -> pq:
    for selector in (".entry-content", "article", ".post-content", "main"):
        el = doc(selector)
        if el.length:
            return el
    return doc


CONTACT_KEYWORDS = ["contacter", "contact", "a propos", "a propos", "nous trouver", "informations"]

def is_contact_heading(text: str) -> bool:
    t = normalize_whitespace(text).lower()
    return any(k in t for k in CONTACT_KEYWORDS)


def extract_description_between_headers(doc: pq) -> str:
    content = main_content(doc)
    pres_h2 = None
    for h2 in content("h2").items():
        if "presentation" in normalize_whitespace(h2.text()).lower():
            pres_h2 = h2
            break

    if pres_h2 is None:
        paras = [normalize_whitespace(p.text()) for p in doc(".entry-content p").items()]
        desc = " ".join([p for p in paras if p][:3])
        return normalize_whitespace(desc)

    parts: List[str] = []
    node = pres_h2.next()
    while node and node.length:
        if node.is_("h2") and is_contact_heading(node.text()):
            break
        if node.is_("p") or node.is_("div") or node.is_("ul"):
            txt = normalize_whitespace(node.text())
            if txt:
                parts.append(txt)
        node = node.next()

    return normalize_whitespace(" ".join(parts))


def extract_contact_block(doc: pq) -> Dict[str, str]:
    content = main_content(doc)
    contact_h2 = None
    for h2 in content("h2").items():
        if is_contact_heading(h2.text()):
            contact_h2 = h2
            break

    data = {
        "adresse": "", "telephone": "", "acces": "",
        "site": "", "twitter": "", "facebook": "", "linkedin": "",
    }

    if contact_h2 is None:
        return data

    ul = contact_h2.next("ul")
    if not ul or ul.length == 0:
        ul = contact_h2.nextAll("ul").eq(0)

    acces_values = []

    for li in ul("li").items():
        raw = normalize_whitespace(li.text())
        raw_low = raw.lower()
        link = li("a").eq(0).attr("href") or ""

        def after_colon(s: str) -> str:
            return normalize_whitespace(s.split(":", 1)[1]) if ":" in s else ""

        if raw_low.startswith("adresse"):
            v = after_colon(raw)
            if v and not data["adresse"]:
                data["adresse"] = v
        elif raw_low.startswith("telephone") or raw_low.startswith("telephone"):
            v = after_colon(raw)
            if v and not data["telephone"]:
                data["telephone"] = v
        elif raw_low.startswith("acces") or raw_low.startswith("acces"):
            v = after_colon(raw)
            if v:
                acces_values.append(v)
        elif raw_low.startswith("site"):
            v = link or after_colon(raw)
            if v and not data["site"]:
                data["site"] = v
        elif raw_low.startswith("twitter"):
            v = link or after_colon(raw)
            if v and not data["twitter"]:
                data["twitter"] = v
        elif raw_low.startswith("facebook"):
            v = link or after_colon(raw)
            if v and not data["facebook"]:
                data["facebook"] = v
        elif raw_low.startswith("linkedin"):
            v = link or after_colon(raw)
            if v and not data["linkedin"]:
                data["linkedin"] = v

    if acces_values:
        data["acces"] = " | ".join(acces_values)

    return data


def extract_publication_date(doc: pq, html: str) -> str:
    published = get_meta(doc, prop="article:published_time") or get_meta(doc, name="article:published_time")
    if published:
        return published
    modified = get_meta(doc, prop="article:modified_time")
    if modified:
        return modified
    time_dt = doc("time.entry-date").attr("datetime") or doc("time.published").attr("datetime")
    if time_dt:
        return normalize_whitespace(time_dt)
    m = re.search(r"was last modified:\s*(.+?)\s*by\s", html, flags=re.IGNORECASE)
    if m:
        return normalize_whitespace(m.group(1))
    return ""


def extract_coords_from_map_embed(html: str) -> tuple:
    m = re.search(r"!3d([\d.\-]+)!2d([\d.\-]+)", html)
    if m:
        return float(m.group(1)), float(m.group(2))
    m = re.search(r"!2d([\d.\-]+)!3d([\d.\-]+)", html)
    if m:
        return float(m.group(2)), float(m.group(1))
    return None, None


def parse_coworking_page(url: str, polite_sleep: float = 0.5) -> Dict[str, str]:
    html = fetch(url)
    doc = pq(html)

    title_h1 = normalize_whitespace(doc("h1").eq(0).text())
    meta_title = normalize_whitespace(doc("head title").text()) or get_meta(doc, prop="og:title")
    meta_description = get_meta(doc, name="description") or get_meta(doc, prop="og:description")
    main_image = extract_main_image(doc)
    description = extract_description_between_headers(doc)
    contact = extract_contact_block(doc)
    pub_date = extract_publication_date(doc, html)
    meta_title_lt_150 = (len(meta_title) < 150) if meta_title else False

    lat_embed, lon_embed = extract_coords_from_map_embed(html)

    time.sleep(polite_sleep)

    return {
        "url": url,
        "titre": title_h1,
        "image_principale": main_image,
        "description": description,
        "adresse": contact["adresse"],
        "telephone": contact["telephone"],
        "acces": contact["acces"],
        "site": contact["site"],
        "twitter": contact["twitter"],
        "facebook": contact["facebook"],
        "linkedin": contact["linkedin"],
        "meta_title": meta_title,
        "meta_description": meta_description,
        "meta_title_lt_150": meta_title_lt_150,
        "date_publication_html": pub_date,
        "lat_embed": lat_embed,
        "lon_embed": lon_embed,
    }


# ─────────────────────────────────────────────
# Geolocalisation
# ─────────────────────────────────────────────

def geocode_address(geolocator: Nominatim, adresse: str, titre: str) -> tuple:
    queries = []
    if adresse:
        queries.append(f"{adresse}, Paris, France")
    if titre:
        queries.append(f"{titre}, Paris, France")

    for query in queries:
        try:
            location = geolocator.geocode(query, timeout=10)
            if location:
                return location.latitude, location.longitude
            time.sleep(1)
        except (GeocoderTimedOut, GeocoderServiceError) as e:
            print(f"Erreur geocodage pour '{query}': {e}")
            time.sleep(2)

    return None, None


def add_geocoding_to_df(df: pd.DataFrame) -> pd.DataFrame:
    geolocator = Nominatim(user_agent="coworking_paris_scraper_v1")
    latitudes, longitudes = [], []

    for _, row in df.iterrows():
        adresse = row.get("adresse", "")
        titre = row.get("titre", "")

        lat = row.get("lat_embed")
        lon = row.get("lon_embed")

        if lat is not None and lon is not None:
            print(f"Coords iframe utilisees : {titre}")
        elif adresse or titre:
            print(f"Geocodage: {titre or adresse}")
            lat, lon = geocode_address(geolocator, adresse, titre)
        else:
            lat, lon = None, None

        latitudes.append(lat)
        longitudes.append(lon)
        time.sleep(1)

    df["latitude"] = latitudes
    df["longitude"] = longitudes
    return df


# ─────────────────────────────────────────────
# Detection de l'arrondissement
# ─────────────────────────────────────────────

def detect_arrondissement(adresse: str) -> Optional[int]:
    """Extrait le numero d'arrondissement depuis une adresse parisienne."""
    if not adresse:
        return None

    # Format : 75001, 75002, ..., 75020
    m = re.search(r"750(\d{2})", adresse)
    if m:
        arr = int(m.group(1))
        if 1 <= arr <= 20:
            return arr

    # Format textuel : "1er", "2eme", "3e", etc.
    m = re.search(r"\b(\d{1,2})\s*(?:er|eme|e)\s*arrondissement", adresse, re.IGNORECASE)
    if m:
        arr = int(m.group(1))
        if 1 <= arr <= 20:
            return arr

    return None


def add_arrondissement_to_df(df: pd.DataFrame) -> pd.DataFrame:
    df["arrondissement"] = df["adresse"].apply(detect_arrondissement)
    return df


# ─────────────────────────────────────────────
# Carte Folium
# ─────────────────────────────────────────────

def build_folium_map(df: pd.DataFrame) -> folium.Map:
    m = folium.Map(
        location=[48.8566, 2.3522],
        zoom_start=12,
        tiles="CartoDB positron"
    )

    for _, row in df.iterrows():
        lat = row.get("latitude")
        lon = row.get("longitude")

        if pd.isna(lat) or pd.isna(lon):
            continue

        titre = row.get("titre") or row.get("url", "")
        adresse = row.get("adresse", "")
        telephone = row.get("telephone", "")
        acces = row.get("acces", "")
        site = row.get("site", "")
        description = (row.get("description") or "")[:200]

        site_link = f'<a href="{site}" target="_blank">Site web</a>' if site else ""
        popup_html = f"""
        <div style="font-family: Arial, sans-serif; min-width: 220px; max-width: 300px;">
            <h4 style="margin:0 0 8px 0; color:#2c3e50;">{titre}</h4>
            {'<p style="margin:2px 0;">Adresse : ' + adresse + '</p>' if adresse else ''}
            {'<p style="margin:2px 0;">Tel : ' + telephone + '</p>' if telephone else ''}
            {'<p style="margin:2px 0;">Acces : ' + acces + '</p>' if acces else ''}
            {'<p style="margin:4px 0;">' + site_link + '</p>' if site_link else ''}
            {'<hr style="margin:6px 0;"><p style="font-size:11px; color:#555; margin:0;">' + description + '</p>' if description else ''}
        </div>
        """

        tooltip_html = f"<b>{titre}</b><br>{adresse}" if adresse else titre

        folium.Marker(
            location=[lat, lon],
            popup=folium.Popup(popup_html, max_width=320),
            tooltip=tooltip_html,
            icon=folium.Icon(color="blue", icon="briefcase", prefix="fa")
        ).add_to(m)

    return m


# ─────────────────────────────────────────────
# Streamlit
# ─────────────────────────────────────────────

def run_streamlit():
    st.set_page_config(page_title="Coworkings Paris", layout="wide")
    st.title("Carte des espaces de coworking - Paris")

    @st.cache_data(show_spinner="Chargement des donnees, merci de patienter...")
    def run_pipeline() -> pd.DataFrame:
        df_idf = extract_idf_coworkings()
        paris_links = df_idf[
            df_idf.apply(lambda r: is_paris_coworking(r["name"], r["url"]), axis=1)
        ].copy()

        details = []
        for url in paris_links["url"].tolist():
            try:
                details.append(parse_coworking_page(url))
            except Exception as e:
                details.append({"url": url, "error": str(e)})

        df = pd.DataFrame(details)
        df = add_geocoding_to_df(df)
        df = add_arrondissement_to_df(df)

        with pd.ExcelWriter(OUTPUT_XLSX, engine="openpyxl") as writer:
            df_idf.to_excel(writer, sheet_name="url_coworking_paris", index=False)
            df.to_excel(writer, sheet_name="details_paris", index=False)

        return df

    # Bouton pour lancer l'affichage de la carte
    if "carte_visible" not in st.session_state:
        st.session_state["carte_visible"] = False

    if not st.session_state["carte_visible"]:
        st.write("Cliquez sur le bouton ci-dessous pour charger et afficher la carte des espaces de coworking parisiens.")
        if st.button("Afficher la carte"):
            st.session_state["carte_visible"] = True
            st.rerun()
        return

    # Pipeline de donnees
    df = run_pipeline()

    # Filtre par arrondissement
    st.subheader("Filtrer par arrondissement")

    arrondissements_labels = ["Tous les arrondissements"] + [
        f"{i}{'er' if i == 1 else 'eme'}" for i in range(1, 21)
    ]

    arrondissement_choisi = st.selectbox(
        "Choisissez un arrondissement :",
        options=arrondissements_labels,
        index=0
    )

    if arrondissement_choisi == "Tous les arrondissements":
        df_filtre = df.copy()
    else:
        numero = int(re.match(r"(\d+)", arrondissement_choisi).group(1))
        df_filtre = df[df["arrondissement"] == numero].copy()

    # Affichage de la carte
    st.subheader("Carte")

    if df_filtre.empty or df_filtre[["latitude", "longitude"]].dropna().empty:
        st.warning("Pas d'espaces de coworking dans cet arrondissement.")
    else:
        carte = build_folium_map(df_filtre)
        st_folium(carte, use_container_width=True, height=600, returned_objects=[])


# ─────────────────────────────────────────────
# Main (CLI)
# ─────────────────────────────────────────────

def main():
    print("=== Etape 1 : Scraping des espaces de coworking ===")
    df_idf = extract_idf_coworkings()
    paris_links = df_idf[df_idf.apply(lambda r: is_paris_coworking(r["name"], r["url"]), axis=1)].copy()

    details = []
    try:
        for url in paris_links["url"].tolist():
            print("Scraping:", url)
            try:
                details.append(parse_coworking_page(url))
            except Exception as e:
                print("Erreur sur", url, "->", e)
                details.append({"url": url, "error": str(e)})
    finally:
        df_paris = pd.DataFrame(details)

    print("\n=== Etape 2 : Geolocalisation ===")
    df_paris = add_geocoding_to_df(df_paris)
    df_paris = add_arrondissement_to_df(df_paris)

    print("\n=== Etape 3 : Export Excel ===")
    with pd.ExcelWriter(OUTPUT_XLSX, engine="openpyxl") as writer:
        df_idf.to_excel(writer, sheet_name="url_coworking_paris", index=False)
        df_paris.to_excel(writer, sheet_name="details_paris", index=False)
    print(f"Fichier Excel genere : {OUTPUT_XLSX}")

    print("\n=== Etape 4 : Generation de la carte ===")
    carte = build_folium_map(df_paris)
    carte.save(OUTPUT_MAP)
    print(f"Carte generee : {OUTPUT_MAP}")

    nb_geocoded = df_paris[["latitude", "longitude"]].dropna().shape[0]
    print(f"\n=== Resume ===")
    print(f"  IDF total     : {len(df_idf)} liens")
    print(f"  Paris filtre  : {len(paris_links)} liens")
    print(f"  Details       : {len(df_paris)} fiches")
    print(f"  Geolocalises  : {nb_geocoded} / {len(df_paris)}")


if __name__ == "__main__":
    import sys
    if "streamlit" in sys.modules:
        run_streamlit()
    else:
        main()