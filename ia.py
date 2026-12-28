"""
Étape 3 de la veille : sélection et résumé des articles par l'IA.

Pour chaque sujet, ce script :
  1. récupère les nouveaux articles (fonctions de collecte.py, sans rien enregistrer) ;
  2. envoie la liste numérotée à l'IA avec la consigne de consigne_gemini.txt ;
  3. reçoit les articles choisis, avec leurs résumés en français
     (nombre maximum par sujet : voir MAX_ARTICLES).

À la fin, il affiche un bilan. Quand les 7 sujets sont traités, il enregistre aussi
les articles retenus dans data/veille_AAAA-MM-JJ.json (pas avec --sujet).
Si les 7 sujets sont en panne, il enregistre ce fichier puis se termine en échec.

Si le fichier du jour est déjà marqué comme envoyé ("envoye": true), le script s'arrête
tout de suite, pour ne pas envoyer deux veilles le même jour (sauf avec --sujet).

L'IA principale est Gemini (gemini-3.8-flash). Si elle échoue (erreur réseau,
quota dépassé, réponse illisible), on bascule sur Groq (openai/gpt-oss-120b).
Si son quota est dépassé (erreur 429), on garde Groq pour tous les sujets suivants.

Les clés sont lues dans le fichier .env (GEMINI_API_KEY, GROQ_API_KEY).

Utilisation :
  python ia.py --sujet ia_avancees   -> traite un seul sujet
  python ia.py                       -> traite tous les sujets
  python ia.py --sujet cyber --groq  -> force l'utilisation de Groq (pour tester)

Pour l'instant, data/deja_vus.json n'est jamais modifié par ce script.
"""

import argparse
import json
import logging
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

import collecte


# ---------------------------------------------------------------------------
# 1. Réglages
# ---------------------------------------------------------------------------

# Le jour de la veille est toujours celui de Paris, quel que soit le réglage de l'ordinateur
FUSEAU = ZoneInfo("Europe/Paris")

FICHIER_ENV = collecte.DOSSIER_PROJET / ".env"
FICHIER_CONSIGNE = collecte.DOSSIER_PROJET / "consigne_gemini.txt"
DOSSIER_DATA = collecte.DOSSIER_PROJET / "data"

MODELE_GEMINI = "gemini-3.8-flash"
URL_GEMINI = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    f"{MODELE_GEMINI}:generateContent"
)

MODELE_GROQ = "openai/gpt-oss-120b"
URL_GROQ = "https://api.groq.com/openai/v1/chat/completions"

# Temps maximum (en secondes) pour attendre la réponse d'une IA
DELAI_IA_SECONDES = 150

# Erreurs passagères : on réessaie avant d'abandonner.
# Le code 429 (quota dépassé) n'est réessayé que pour Groq, dont la limite est par minute.
# Gemini est limité à 20 demandes par jour : réessayer gaspillerait le quota.
CODES_A_REESSAYER_GEMINI = {500, 503}
CODES_A_REESSAYER_GROQ = {429, 500, 503}
NB_TENTATIVES_GEMINI = 2
NB_TENTATIVES_GROQ = 3
ATTENTE_SECONDES = 10  # doublée à chaque nouvelle tentative

# Temps minimum entre deux demandes envoyées à Groq (limite de jetons par minute)
INTERVALLE_GROQ_SECONDES = 60
# Temps minimum entre deux demandes envoyées à Gemini (limite de demandes par minute)
INTERVALLE_GEMINI_SECONDES = 13

# Nombre maximum d'articles envoyés à l'IA pour un sujet
MAX_CANDIDATS = 40
# Et nombre maximum venant d'une même source, pour qu'aucune ne prenne toute la place
MAX_PAR_SOURCE = 8

# Nombre maximum d'articles que l'IA peut choisir pour chaque sujet.
# Pour en recevoir plus ou moins, il suffit de changer le nombre.
MAX_ARTICLES = {
    "souverainete": 1,
    "reseaux": 1,
    "opensource": 1,
    "ia_ecologie": 1,
    "ia_metiers": 1,
    "cyber": 5,
    "ia_avancees": 1,
}

# Angle à privilégier pour chaque sujet (repris du tableau des 7 sujets du brief)
ANGLES = {
    "souverainete": "Peut-on se passer de Microsoft en France ? Enjeux et difficultés, "
                    "pour l'État et les entreprises.",
    "reseaux": "Les grandes pannes d'Internet et leurs causes. "
               "La fibre, la 5G et les opérateurs en France. L'avancée d'IPv6. "
               "Les protocoles et les outils réseau utiles à un administrateur.",
    "opensource": "Jusqu'où peut-on l'utiliser, et quelles sont ses limites ?",
    "ia_ecologie": "L'impact réel, l'IA frugale et l'IA au service du climat.",
    "ia_metiers": "Quels métiers l'IA transforme, et comment s'y adapter.",
    "cyber": "Les cyberattaques et les fuites de données, surtout en France et en Europe. "
             "Les failles graves dans des outils utilisés en entreprise. "
             "Les changements de sécurité utiles à un administrateur, par exemple chez Microsoft. "
             "L'usage de l'IA par les attaquants et les défenseurs. "
             "Ne choisis pas deux articles sur le même événement. "
             "Si une attaque est seulement revendiquée par des pirates, "
             "précise-le dans le résumé.",
    "ia_avancees": "Les nouveaux modèles, les innovations et les percées scientifiques, "
                   "en commençant par les plus importants. "
                   "Écarte les articles sur la cybersécurité, traités dans un autre sujet.",
}

journal = logging.getLogger("ia")


# Heure du dernier envoi à chaque IA, par exemple {"Groq": 1234.5} (vide au départ)
derniers_envois = {}

# Passe à True dès que Gemini signale un quota dépassé : on ne l'appelle plus ensuite
quota_gemini_depasse = False


# ---------------------------------------------------------------------------
# 2. Clés, candidats et consigne
# ---------------------------------------------------------------------------

def charger_env():
    """
    Lit le fichier .env (lignes CLE=valeur) et place les valeurs dans os.environ.
    Les lignes vides et les commentaires (#) sont ignorés.
    """
    if not FICHIER_ENV.exists():
        return
    with open(FICHIER_ENV, encoding="utf-8") as fichier:
        for ligne in fichier:
            ligne = ligne.strip()
            if not ligne or ligne.startswith("#") or "=" not in ligne:
                continue
            cle, valeur = ligne.split("=", 1)
            valeur = valeur.strip().strip('"').strip("'")
            # Une variable déjà définie dans le terminal reste prioritaire
            os.environ.setdefault(cle.strip(), valeur)


def limiter_candidats(articles):
    """
    Remplit la liste à tour de rôle entre les sources : d'abord l'article le plus
    récent de chaque source, puis le deuxième de chaque source, etc.
    S'arrête à MAX_PAR_SOURCE articles par source et MAX_CANDIDATS au total.
    """
    # Range les articles par source, du plus récent au plus ancien
    par_source = {}
    for article in sorted(articles, key=lambda a: a["date"], reverse=True):
        par_source.setdefault(article["source"], []).append(article)

    gardes = []
    for tour in range(MAX_PAR_SOURCE):
        for articles_source in par_source.values():
            if tour < len(articles_source):
                gardes.append(articles_source[tour])
    return gardes[:MAX_CANDIDATS]


def formater_candidats(articles):
    """Transforme la liste d'articles en texte numéroté (à partir de 1) pour l'IA."""
    lignes = []
    for numero, article in enumerate(articles, start=1):
        lignes.append(f"{numero}. {article['titre']}")
        lignes.append(f"   Source : {article['source']} ({article['etiquette']})")
        if article["description"]:
            lignes.append(f"   Description : {article['description']}")
        lignes.append("")
    return "\n".join(lignes)


def construire_consigne(cle_sujet, articles):
    """Remplit le modèle de consigne_gemini.txt pour un sujet."""
    modele = FICHIER_CONSIGNE.read_text(encoding="utf-8")
    # On utilise replace() et pas format() : la consigne contient des accolades
    # (l'exemple de JSON) qui feraient planter format().
    return (modele
            .replace("{nom_sujet}", collecte.SUJETS[cle_sujet])
            .replace("{angle}", ANGLES[cle_sujet])
            .replace("{nb_max}", str(MAX_ARTICLES[cle_sujet]))
            .replace("{liste_des_candidats}", formater_candidats(articles)))


# ---------------------------------------------------------------------------
# 3. Appels aux IA
# ---------------------------------------------------------------------------

class ErreurHTTP(RuntimeError):
    """Erreur renvoyée par le service d'IA, avec son code HTTP."""
    def __init__(self, code, detail):
        super().__init__(f"HTTP {code} : {detail}")
        self.code = code


def patienter(nom_ia, intervalle):
    """Attend, si besoin, que intervalle secondes se soient écoulées depuis le dernier envoi à cette IA."""
    if nom_ia in derniers_envois:
        attente = derniers_envois[nom_ia] + intervalle - time.monotonic()
        if attente > 0:
            journal.info("Pause de %d s avant la prochaine demande à %s", round(attente), nom_ia)
            time.sleep(attente)
    derniers_envois[nom_ia] = time.monotonic()


def patienter_gemini():
    patienter("Gemini", INTERVALLE_GEMINI_SECONDES)


def patienter_groq():
    patienter("Groq", INTERVALLE_GROQ_SECONDES)


def envoyer_requete(url, entetes, corps, nb_tentatives, codes_a_reessayer, avant_envoi=None):
    """
    Envoie une requête POST en JSON et renvoie la réponse décodée.
    Fait au plus nb_tentatives envois, et ne réessaie que pour les codes_a_reessayer.
    avant_envoi : fonction appelée avant chaque envoi, nouvelles tentatives comprises.
    """
    for tentative in range(1, nb_tentatives + 1):
        if avant_envoi:
            avant_envoi()
        try:
            return envoyer_une_fois(url, entetes, corps)
        except ErreurHTTP as erreur:
            if erreur.code not in codes_a_reessayer or tentative == nb_tentatives:
                raise
            attente = ATTENTE_SECONDES * 2 ** (tentative - 1)
            journal.info("HTTP %d, nouvelle tentative dans %d s", erreur.code, attente)
            time.sleep(attente)


def envoyer_une_fois(url, entetes, corps):
    """Envoie une seule requête POST en JSON et renvoie la réponse décodée."""
    requete = urllib.request.Request(
        url,
        data=json.dumps(corps).encode("utf-8"),
        headers={"Content-Type": "application/json", **entetes},
        method="POST",
    )
    try:
        with urllib.request.urlopen(requete, timeout=DELAI_IA_SECONDES) as reponse:
            return json.load(reponse)
    except urllib.error.HTTPError as erreur:
        # On récupère le message d'erreur renvoyé par le service (quota, modèle inconnu...)
        detail = erreur.read().decode("utf-8", errors="replace")[:500]
        raise ErreurHTTP(erreur.code, detail) from None


def demander_gemini(consigne):
    """Envoie la consigne à Gemini et renvoie le texte de sa réponse."""
    cle = os.environ.get("GEMINI_API_KEY")
    if not cle:
        raise RuntimeError("GEMINI_API_KEY absente du fichier .env")
    corps = {
        "contents": [{"parts": [{"text": consigne}]}],
        # On demande directement du JSON, pour éviter le texte autour
        "generationConfig": {"responseMimeType": "application/json"},
    }
    reponse = envoyer_requete(URL_GEMINI, {"x-goog-api-key": cle}, corps,
                              NB_TENTATIVES_GEMINI, CODES_A_REESSAYER_GEMINI,
                              avant_envoi=patienter_gemini)
    morceaux = reponse["candidates"][0]["content"]["parts"]
    return "".join(m.get("text", "") for m in morceaux)


def demander_groq(consigne):
    """Envoie la consigne à Groq (gpt-oss-120b) et renvoie le texte de sa réponse."""
    cle = os.environ.get("GROQ_API_KEY")
    if not cle:
        raise RuntimeError("GROQ_API_KEY absente du fichier .env")
    corps = {
        "model": MODELE_GROQ,
        "messages": [{"role": "user", "content": consigne}],
        "response_format": {"type": "json_object"},
    }
    entetes = {
        "Authorization": f"Bearer {cle}",
        # Groq est derrière Cloudflare, qui refuse le User-Agent par défaut de Python
        "User-Agent": collecte.USER_AGENT,
    }
    reponse = envoyer_requete(URL_GROQ, entetes, corps,
                              NB_TENTATIVES_GROQ, CODES_A_REESSAYER_GROQ,
                              avant_envoi=patienter_groq)
    # Groq est limité à 8 000 jetons par minute, demande et réponse comprises
    jetons = reponse.get("usage", {})
    journal.info("Jetons Groq : %s au total (demande : %s, réponse : %s)",
                 jetons.get("total_tokens"), jetons.get("prompt_tokens"),
                 jetons.get("completion_tokens"))
    return reponse["choices"][0]["message"]["content"]


def nettoyer_texte(valeur):
    """Renvoie le texte sans espaces autour, ou une chaîne vide si ce n'est pas du texte."""
    return valeur.strip() if isinstance(valeur, str) else ""


def lire_reponse(texte, nb_candidats, nb_max):
    """
    Vérifie la réponse de l'IA et la renvoie sous forme de dictionnaire
    {"articles": [{"numero": int, "resume": str, "raison": str}, ...], "raison": str}.
    Un article mal rempli est ignoré, les autres sont gardés (nb_max au maximum).
    Lève une exception si la réponse est illisible ou si tous les articles sont mal remplis.
    """
    texte = texte.strip()
    # Au cas où l'IA entoure quand même le JSON de ```json ... ```
    if texte.startswith("```"):
        texte = texte.strip("`").removeprefix("json").strip()
    donnees = json.loads(texte)
    if not isinstance(donnees, dict) or not isinstance(donnees.get("articles"), list):
        raise ValueError("la réponse ne contient pas de liste « articles »")

    gardes = []
    numeros_gardes = set()
    for element in donnees["articles"]:
        if not isinstance(element, dict):
            journal.warning("Article ignoré : format incorrect")
            continue
        numero = element.get("numero")
        # Certaines IA écrivent le numéro entre guillemets : "3" au lieu de 3
        if isinstance(numero, str) and numero.strip().isdecimal():
            numero = int(numero)
        resume = nettoyer_texte(element.get("resume"))

        # type() et pas isinstance() : pour Python, True compterait comme le nombre 1
        if type(numero) is not int or not 1 <= numero <= nb_candidats:
            journal.warning("Article ignoré : numéro hors liste (%s)", numero)
        elif numero in numeros_gardes:
            journal.warning("Article ignoré : numéro %d en double", numero)
        elif not resume:
            journal.warning("Article ignoré : résumé vide (numéro %d)", numero)
        else:
            numeros_gardes.add(numero)
            gardes.append({
                "numero": numero,
                "resume": resume,
                "raison": nettoyer_texte(element.get("raison")),
            })

    # L'IA a choisi des articles, mais aucun n'est utilisable : c'est un échec
    if donnees["articles"] and not gardes:
        raise ValueError("tous les articles choisis sont mal remplis")

    if len(gardes) > nb_max:
        journal.warning("%d articles choisis : seuls les %d premiers sont gardés",
                        len(gardes), nb_max)
    return {
        "articles": gardes[:nb_max],
        "raison": nettoyer_texte(donnees.get("raison")),
    }


def choisir_articles(cle_sujet, articles, forcer_groq=False):
    """
    Demande à l'IA de choisir des articles parmi la liste (une seule demande par sujet).
    Essaie Gemini puis Groq. Renvoie (résultat, nom du modèle utilisé).
    Gemini est ignoré si son quota a déjà été dépassé pendant ce lancement.
    """
    global quota_gemini_depasse
    consigne = construire_consigne(cle_sujet, articles)
    services = [(MODELE_GEMINI, demander_gemini), (MODELE_GROQ, demander_groq)]
    if forcer_groq or quota_gemini_depasse:
        services = services[1:]

    for nom_modele, demander in services:
        try:
            texte = demander(consigne)
            return lire_reponse(texte, len(articles), MAX_ARTICLES[cle_sujet]), nom_modele
        except Exception as erreur:
            journal.warning("Échec avec %s -> %s : %s",
                            nom_modele, type(erreur).__name__, erreur)
            if (nom_modele == MODELE_GEMINI and isinstance(erreur, ErreurHTTP)
                    and erreur.code == 429):
                quota_gemini_depasse = True
                journal.warning("Quota Gemini dépassé : Groq sera utilisé pour les sujets suivants")

    raise RuntimeError("aucune IA n'a pu répondre")


# ---------------------------------------------------------------------------
# 4. Affichage
# ---------------------------------------------------------------------------

def afficher_resultat(cle_sujet, articles, resultat, nom_modele):
    print()
    print("-" * 70)
    print(f"{collecte.SUJETS[cle_sujet].upper()}  ({len(articles)} candidats, {nom_modele})")
    print("-" * 70)
    if not resultat["articles"]:
        print("Aucun article retenu.")
        print()
        print(f"  Raison : {resultat['raison']}")
    for choix in resultat["articles"]:
        article = articles[choix["numero"] - 1]
        print(f"• {article['titre']}")
        print(f"  {article['source']} [{article['etiquette']}]")
        print(f"  {article['lien']}")
        print()
        print(f"  {choix['resume']}")
        print()
        print(f"  Raison : {choix['raison']}")
        print()


def afficher_bilan(nb_collectes, nb_nouveaux, bilans):
    """
    Affiche le bilan final. bilans contient un dictionnaire par sujet traité :
    sujet, nb_candidats, nb_envoyes, etat, articles (liste, vide si rien), ia (ou None).
    """
    nb_retenus = sum(len(b["articles"]) for b in bilans)
    en_panne = [b for b in bilans if b["etat"] == "en panne"]

    print()
    print("=" * 70)
    print("BILAN")
    print("=" * 70)
    print(f"Articles collectés : {nb_collectes}, dont {nb_nouveaux} nouveaux")
    print(f"Articles retenus : {nb_retenus} pour {len(bilans)} sujet(s) traité(s)")
    print("\nPar sujet :")
    for bilan in bilans:
        print(f"  - {collecte.SUJETS[bilan['sujet']]}")
        print(f"      Candidats : {bilan['nb_candidats']}, dont {bilan['nb_envoyes']} envoyés à l'IA")
        print(f"      IA utilisée : {bilan['ia'] or 'aucune'}")
        for article in bilan["articles"]:
            print(f"      Retenu : {article['titre']} ({article['source']})")
        if not bilan["articles"]:
            print(f"      Retenu : rien ({bilan['etat']})")

    noms_en_panne = [collecte.SUJETS[b["sujet"]] for b in en_panne]
    print(f"\nSujets en panne : {', '.join(noms_en_panne) or 'aucun'}")


# ---------------------------------------------------------------------------
# 5. Fichier du jour : data/veille_AAAA-MM-JJ.json
# ---------------------------------------------------------------------------

def jour_de_paris():
    """Renvoie la date du jour à Paris, sous forme de texte (AAAA-MM-JJ)."""
    return datetime.now(FUSEAU).date().isoformat()


def chemin_veille(jour):
    """Renvoie le chemin du fichier de la veille pour un jour donné (texte AAAA-MM-JJ)."""
    return DOSSIER_DATA / f"veille_{jour}.json"


def veille_deja_envoyee(jour):
    """Indique si le fichier de ce jour existe et s'il est marqué comme envoyé."""
    chemin = chemin_veille(jour)
    if not chemin.exists():
        return False
    try:
        contenu = json.loads(chemin.read_text(encoding="utf-8"))
    except ValueError:
        # Fichier abîmé (écriture interrompue, par exemple) : on le refera entièrement
        journal.warning("Fichier du jour illisible, il sera remplacé : %s", chemin)
        return False
    return contenu.get("envoye") is True


def enregistrer_veille(bilans):
    """
    Écrit les articles retenus et les sujets en panne dans le fichier du jour.
    Un deuxième lancement le même jour remplace le fichier. Renvoie son chemin.
    """
    jour = jour_de_paris()  # par exemple 2026-12-22
    contenu = {
        "date": jour,
        "envoye": False,  # envoi.py le passera à True après l'envoi sur Telegram
        "articles": [article for b in bilans for article in b["articles"]],
        "sujets_en_panne": [b["sujet"] for b in bilans if b["etat"] == "en panne"],
    }
    DOSSIER_DATA.mkdir(exist_ok=True)  # crée le dossier data/ si besoin
    chemin = chemin_veille(jour)
    with open(chemin, "w", encoding="utf-8") as fichier:
        json.dump(contenu, fichier, ensure_ascii=False, indent=2)
    return chemin


# ---------------------------------------------------------------------------
# Programme principal
# ---------------------------------------------------------------------------

def main():
    analyseur = argparse.ArgumentParser(description="Sélection des articles par l'IA.")
    analyseur.add_argument("--sujet", choices=list(collecte.SUJETS),
                           help="ne traiter que ce sujet (par défaut : tous)")
    analyseur.add_argument("--groq", action="store_true",
                           help="utiliser directement Groq au lieu de Gemini")
    options = analyseur.parse_args()

    # Protection contre le double envoi. Avec --sujet, le fichier du jour n'est pas
    # modifié : il n'y a donc aucun risque, et on peut continuer.
    if not options.sujet and veille_deja_envoyee(jour_de_paris()):
        journal.info("La veille du jour a déjà été envoyée : rien à faire, arrêt.")
        return

    charger_env()

    # Collecte sans rien enregistrer dans data/deja_vus.json
    sources = collecte.lire_sources()
    articles, _echecs = collecte.collecter(sources)
    nouveaux = collecte.retirer_deja_vus(articles, collecte.charger_deja_vus())
    journal.info("%d nouveaux articles collectés", len(nouveaux))

    sujets = [options.sujet] if options.sujet else list(collecte.SUJETS)
    bilans = []
    ids_retenus = set()  # articles déjà retenus : on ne les propose plus aux sujets suivants
    for cle_sujet in sujets:
        tous_candidats = [a for a in nouveaux
                          if cle_sujet in a["sujets"] and a["id"] not in ids_retenus]
        candidats = limiter_candidats(tous_candidats)
        bilan = {
            "sujet": cle_sujet,
            "nb_candidats": len(tous_candidats),
            "nb_envoyes": len(candidats),
            "etat": "aucun candidat",  # corrigé plus bas si l'IA est interrogée
            "articles": [],
            "ia": None,
        }
        bilans.append(bilan)

        if not candidats:
            journal.info("%s : aucun candidat, sujet ignoré", collecte.SUJETS[cle_sujet])
            continue

        journal.info("%s : %d candidats envoyés à l'IA",
                     collecte.SUJETS[cle_sujet], len(candidats))
        try:
            resultat, nom_modele = choisir_articles(cle_sujet, candidats, options.groq)
        except RuntimeError as erreur:
            journal.error("%s : %s", collecte.SUJETS[cle_sujet], erreur)
            bilan["etat"] = "en panne"
            continue

        bilan["ia"] = nom_modele
        bilan["etat"] = "retenu" if resultat["articles"] else "aucun article ne convient"
        for choix in resultat["articles"]:
            article = candidats[choix["numero"] - 1]
            ids_retenus.add(article["id"])
            bilan["articles"].append({
                # Identifiant repris de collecte.py : envoi.py le notera dans deja_vus.json
                "id": article["id"],
                "sujet": cle_sujet,
                "titre": article["titre"],
                "lien": article["lien"],
                "source": article["source"],
                "etiquette": article["etiquette"],
                "date": article["date"],
                "resume": choix["resume"],
                "raison": choix["raison"],
                "ia": nom_modele,
            })
        afficher_resultat(cle_sujet, candidats, resultat, nom_modele)

    afficher_bilan(len(articles), len(nouveaux), bilans)

    # Le fichier du jour n'a de sens que si tous les sujets ont été traités
    if options.sujet:
        journal.info("Option --sujet : le fichier du jour n'est pas créé")
    else:
        chemin = enregistrer_veille(bilans)
        journal.info("Fichier du jour enregistré : %s", chemin)
        # Code de sortie 1 = échec : GitHub Actions pourra ainsi prévenir par e-mail
        if all(bilan["etat"] == "en panne" for bilan in bilans):
            journal.error("Tous les sujets sont en panne : fin en échec")
            sys.exit(1)


if __name__ == "__main__":
    main()
