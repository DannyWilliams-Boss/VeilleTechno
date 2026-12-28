"""
Étape 2 de la veille : collecte des articles + anti-doublon.

Ce script :
  1. lit la liste des sources dans sources.yaml ;
  2. télécharge chaque flux RSS/Atom ;
  3. garde les articles publiés dans les 48 dernières heures ;
  4. retire les articles déjà vus (fichier data/deja_vus.json) ;
  5. affiche un résumé regroupé par sujet.

Utilisation :
  python collecte.py          -> mode normal : les nouveaux articles sont mémorisés
  python collecte.py --test   -> mode test : rien n'est enregistré
"""

import argparse
import gzip
import html
import json
import logging
import re
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import feedparser
import yaml


# ---------------------------------------------------------------------------
# 1. Réglages
# ---------------------------------------------------------------------------

# Dossier du projet (celui qui contient ce fichier), pour trouver les autres fichiers
DOSSIER_PROJET = Path(__file__).parent
FICHIER_SOURCES = DOSSIER_PROJET / "sources.yaml"
FICHIER_DEJA_VUS = DOSSIER_PROJET / "data" / "deja_vus.json"

# Temps maximum (en secondes) pour télécharger un flux avant d'abandonner
DELAI_MAX_SECONDES = 20

# On ne garde que les articles publiés depuis moins de 48 heures
FENETRE_HEURES = 48

# Nom sous lequel le script se présente aux sites (User-Agent)
USER_AGENT = "VeilleTechno/1.0 (veille technologique personnelle, lecteur RSS)"

# Durée pendant laquelle on se souvient d'un article dans data/deja_vus.json.
# Au-delà, on l'oublie : il est de toute façon trop vieux pour la fenêtre de 48 h.
DUREE_MEMOIRE_JOURS = 30

# Longueur maximale de la courte description
LONGUEUR_DESCRIPTION = 300

# Phrase ajoutée par certains sites (IT-Connect, ZATAZ, Cyberattaque.org) à la fin de
# leurs descriptions, par exemple : <p>Le post <a>Titre</a> a été publié sur <a>Site</a>.</p>
# On ne reconnaît que ce paragraphe précis, placé tout à la fin ($).
PHRASE_DE_FIN = re.compile(
    r"<p>\s*(?:Le post|L['’]article|Cet article)\s+<a [^>]*>[^<]*</a>\s+"
    r"(?:a été publié sur|est apparu en premier sur)\s+<a [^>]*>[^<]*</a>\s*\.?\s*</p>\s*$"
)

# Noms lisibles des sujets, dans l'ordre d'affichage (repris des commentaires de sources.yaml)
SUJETS = {
    "souverainete": "Souveraineté numérique",
    "reseaux": "Réseaux et Internet",
    "opensource": "Open source en entreprise",
    "ia_ecologie": "Impact environnemental de l'IA",
    "ia_metiers": "IA et métiers de l'informatique",
    "cyber": "Cybersécurité",
    "ia_avancees": "Avancées de l'IA",
}

# Journal d'exécution : les messages s'affichent dans le terminal avec l'heure et le niveau
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
journal = logging.getLogger("collecte")


# ---------------------------------------------------------------------------
# 2. Lecture des sources et téléchargement des flux
# ---------------------------------------------------------------------------

def lire_sources():
    """Lit sources.yaml et renvoie la liste des sources."""
    with open(FICHIER_SOURCES, encoding="utf-8") as fichier:
        contenu = yaml.safe_load(fichier)
    return contenu["sources"]


def telecharger_flux(url):
    """
    Télécharge le flux à l'adresse donnée et le renvoie déjà analysé par feedparser.
    En cas de problème, une exception est levée (elle sera gérée par l'appelant).
    """
    entetes = {
        "User-Agent": USER_AGENT,
        # On accepte les réponses compressées en gzip (certains sites, comme
        # Google DeepMind, les envoient compressées même sans qu'on le demande)
        "Accept-Encoding": "gzip",
    }
    requete = urllib.request.Request(url, headers=entetes)
    with urllib.request.urlopen(requete, timeout=DELAI_MAX_SECONDES) as reponse:
        donnees = reponse.read()
        # Si le serveur indique que la réponse est compressée, on la décompresse
        if reponse.headers.get("Content-Encoding", "").lower() == "gzip":
            donnees = gzip.decompress(donnees)
    return feedparser.parse(donnees)


# ---------------------------------------------------------------------------
# 3. Extraction des articles
# ---------------------------------------------------------------------------

def date_article(entree):
    """
    Renvoie la date de publication de l'article (en heure UTC),
    ou None si le flux n'en donne pas.
    """
    # feedparser range la date déjà découpée dans published_parsed (ou updated_parsed)
    date_brute = entree.get("published_parsed") or entree.get("updated_parsed")
    if date_brute is None:
        return None
    # date_brute contient : année, mois, jour, heure, minute, seconde, ...
    return datetime(*date_brute[:6], tzinfo=timezone.utc)


def nettoyer_description(texte):
    """Retire le HTML d'une description et la raccourcit."""
    # On décode d'abord : certains flux (LeMagIT) écrivent leurs balises &lt;p&gt;
    texte = html.unescape(texte or "")              # &lt;p&gt; -> <p>, &eacute; -> é, etc.
    texte = PHRASE_DE_FIN.sub("", texte)            # enlève « Le post … a été publié sur … »
    texte = re.sub(r"<[^>]+>", " ", texte)          # enlève les balises <...>
    texte = html.unescape(texte)                    # codes encodés deux fois (&amp;nbsp;)
    texte = " ".join(texte.split())                 # espaces et retours à la ligne en trop
    if len(texte) > LONGUEUR_DESCRIPTION:
        texte = texte[:LONGUEUR_DESCRIPTION].rsplit(" ", 1)[0] + "…"
    return texte


def extraire_articles(flux, source, date_limite):
    """
    Transforme les entrées d'un flux en articles (dictionnaires simples),
    en ne gardant que ceux publiés après date_limite.
    """
    articles = []
    for entree in flux.entries:
        date = date_article(entree)
        if date is None or date < date_limite:
            continue  # pas de date ou trop ancien : on ignore

        lien = entree.get("link", "")
        articles.append({
            # Identifiant pour l'anti-doublon : le guid s'il existe, sinon le lien
            "id": entree.get("id") or lien,
            "titre": entree.get("title", "(sans titre)").strip(),
            "lien": lien,
            "date": date.isoformat(),
            "source": source["nom"],
            "etiquette": source["etiquette"],
            "sujets": source["sujets"],
            "description": nettoyer_description(entree.get("summary", "")),
        })
    return articles


def collecter(sources):
    """
    Parcourt toutes les sources. Renvoie :
      - la liste des articles récents ;
      - la liste des sources en échec (nom + raison).
    """
    date_limite = datetime.now(timezone.utc) - timedelta(hours=FENETRE_HEURES)
    tous_les_articles = []
    echecs = []

    for source in sources:
        nom = source["nom"]
        try:
            flux = telecharger_flux(source["url"])
        except Exception as erreur:
            # N'importe quel problème (délai dépassé, erreur 404, site injoignable...) :
            # on le note dans le journal et on passe à la source suivante.
            raison = f"{type(erreur).__name__} : {erreur}"
            journal.warning("Échec pour %s -> %s", nom, raison)
            echecs.append((nom, raison))
            continue

        if len(flux.entries) == 0:
            raison = "flux vide ou illisible"
            journal.warning("Échec pour %s -> %s", nom, raison)
            echecs.append((nom, raison))
            continue

        articles = extraire_articles(flux, source, date_limite)
        journal.info("%s : %d entrées, %d de moins de %d h",
                     nom, len(flux.entries), len(articles), FENETRE_HEURES)
        tous_les_articles.extend(articles)

    return tous_les_articles, echecs


# ---------------------------------------------------------------------------
# 4. Anti-doublon : data/deja_vus.json
# ---------------------------------------------------------------------------

def charger_deja_vus():
    """
    Lit data/deja_vus.json. C'est un dictionnaire :
      identifiant de l'article -> date à laquelle on l'a vu pour la première fois.
    Si le fichier n'existe pas encore, on part d'un dictionnaire vide.
    """
    if not FICHIER_DEJA_VUS.exists():
        return {}
    with open(FICHIER_DEJA_VUS, encoding="utf-8") as fichier:
        return json.load(fichier)


def enregistrer_deja_vus(deja_vus):
    """Écrit le dictionnaire des articles déjà vus dans data/deja_vus.json."""
    FICHIER_DEJA_VUS.parent.mkdir(exist_ok=True)  # crée le dossier data/ si besoin
    with open(FICHIER_DEJA_VUS, "w", encoding="utf-8") as fichier:
        json.dump(deja_vus, fichier, ensure_ascii=False, indent=2)


def purger_deja_vus(deja_vus):
    """
    Renvoie un nouveau dictionnaire sans les articles vus il y a plus de
    DUREE_MEMOIRE_JOURS jours, pour que le fichier ne grossisse pas sans fin.
    """
    date_limite = datetime.now(timezone.utc) - timedelta(days=DUREE_MEMOIRE_JOURS)
    a_garder = {}
    for identifiant, date_vu in deja_vus.items():
        # La date est enregistrée en texte (format ISO) : on la reconvertit en date
        if datetime.fromisoformat(date_vu) >= date_limite:
            a_garder[identifiant] = date_vu
    return a_garder


def retirer_deja_vus(articles, deja_vus):
    """Garde seulement les articles jamais vus (ni lors d'un lancement précédent, ni en double dans ce lancement)."""
    nouveaux = []
    vus_ce_lancement = set()
    for article in articles:
        identifiant = article["id"]
        if identifiant in deja_vus or identifiant in vus_ce_lancement:
            continue
        vus_ce_lancement.add(identifiant)
        nouveaux.append(article)
    return nouveaux


# ---------------------------------------------------------------------------
# 5. Affichage du résumé
# ---------------------------------------------------------------------------

def afficher_resume(articles, echecs, nb_sources, mode_test):
    """Affiche un résumé lisible : compte par sujet, échecs, puis articles par sujet."""
    # Range les articles par sujet. Un article peut apparaître dans plusieurs sujets
    # si sa source en couvre plusieurs (l'IA choisira à l'étape 3).
    par_sujet = {cle: [] for cle in SUJETS}
    for article in articles:
        for sujet in article["sujets"]:
            par_sujet.setdefault(sujet, []).append(article)

    print()
    print("=" * 70)
    print(f"RÉSUMÉ DE LA COLLECTE {'(MODE TEST : rien enregistré)' if mode_test else ''}")
    print("=" * 70)
    print(f"Sources interrogées : {nb_sources}  |  en échec : {len(echecs)}")
    print(f"Nouveaux articles (moins de {FENETRE_HEURES} h) : {len(articles)}")

    print("\nNombre d'articles par sujet :")
    for cle, liste in par_sujet.items():
        print(f"  - {SUJETS.get(cle, cle):<35} {len(liste)}")

    print("\nSources en échec :")
    if not echecs:
        print("  (aucune)")
    for nom, raison in echecs:
        print(f"  - {nom} : {raison}")

    for cle, liste in par_sujet.items():
        print()
        print("-" * 70)
        print(f"{SUJETS.get(cle, cle).upper()} ({len(liste)})")
        print("-" * 70)
        if not liste:
            print("  (aucun nouvel article)")
        # Du plus récent au plus ancien
        for article in sorted(liste, key=lambda a: a["date"], reverse=True):
            date_lisible = article["date"][:16].replace("T", " ")
            print(f"• {article['titre']}")
            print(f"  {article['source']} [{article['etiquette']}] – {date_lisible} UTC")
            print(f"  {article['lien']}")
            if article["description"]:
                print(f"  {article['description']}")


# ---------------------------------------------------------------------------
# Programme principal
# ---------------------------------------------------------------------------

def main():
    # Lecture de l'option --test sur la ligne de commande
    analyseur = argparse.ArgumentParser(description="Collecte des articles de la veille.")
    analyseur.add_argument("--test", action="store_true",
                           help="mode test : n'enregistre rien dans data/deja_vus.json")
    options = analyseur.parse_args()

    sources = lire_sources()
    journal.info("%d sources à interroger", len(sources))

    articles, echecs = collecter(sources)

    deja_vus = charger_deja_vus()
    nouveaux = retirer_deja_vus(articles, deja_vus)
    journal.info("%d articles récents, dont %d nouveaux", len(articles), len(nouveaux))

    if options.test:
        journal.info("Mode test : data/deja_vus.json n'est pas modifié")
    else:
        maintenant = datetime.now(timezone.utc).isoformat()
        for article in nouveaux:
            deja_vus[article["id"]] = maintenant

        nb_avant = len(deja_vus)
        deja_vus = purger_deja_vus(deja_vus)
        journal.info("%d articles de plus de %d jours oubliés",
                     nb_avant - len(deja_vus), DUREE_MEMOIRE_JOURS)

        enregistrer_deja_vus(deja_vus)
        journal.info("%d articles ajoutés à data/deja_vus.json", len(nouveaux))

    afficher_resume(nouveaux, echecs, len(sources), options.test)


if __name__ == "__main__":
    main()
