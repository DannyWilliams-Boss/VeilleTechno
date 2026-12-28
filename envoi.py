"""
Étape 4 de la veille : envoi des articles du jour sur Telegram.

Ce script lit le fichier du jour créé par ia.py (data/veille_AAAA-MM-JJ.json)
et prépare le message, sous deux formes :
  - le message enrichi (méthode sendRichMessage de Telegram), avec de vrais titres ;
  - le message classique (méthode sendMessage), qui sert seulement de repli
    si Telegram refuse le message enrichi.

Si l'envoi réussit, il marque le fichier du jour comme envoyé et note les articles
dans data/deja_vus.json. S'il échoue 3 fois, il ne note rien et se termine en erreur.

Le token et le chat ID sont lus dans .env (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID).

Utilisation :
  python envoi.py --apercu   -> affiche les deux formes dans le terminal, sans rien envoyer
  python envoi.py --test     -> envoie vraiment le message, mais n'enregistre rien
  python envoi.py            -> mode normal
"""

import argparse
import html
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timezone

import collecte
import ia


# ---------------------------------------------------------------------------
# 1. Réglages
# ---------------------------------------------------------------------------

URL_TELEGRAM = "https://api.telegram.org"

# Temps maximum (en secondes) pour attendre la réponse de Telegram
DELAI_TELEGRAM_SECONDES = 30

NB_ESSAIS = 3
PAUSE_SECONDES = 10       # entre deux essais
PAUSE_MAX_SECONDES = 120  # limite, si Telegram demande lui-même d'attendre longtemps

# Codes d'erreur qui font passer au message classique :
# 400 = contenu refusé, 404 = méthode sendRichMessage inconnue
CODES_FORMAT_REFUSE = {400, 404}

# Longueur maximale d'un message classique (un message enrichi accepte 32 768 caractères)
LONGUEUR_MAX_CLASSIQUE = 4096

# Ligne de séparation entre deux sujets du message classique, qui ne connaît pas la balise <hr/>
SEPARATION_CLASSIQUE = "\n\n──────────────\n\n"

EMOJIS = {
    "souverainete": "🏛️",
    "reseaux": "🌐",
    "opensource": "🐧",
    "ia_ecologie": "🌱",
    "ia_metiers": "💼",
    "cyber": "🛡️",
    "ia_avancees": "🚀",
}

# Étiquettes de fiabilité de sources.yaml, en version lisible
ETIQUETTES = {
    "institution": "Institution",
    "presse": "Presse",
    "engagee": "Source engagée",
}

# Noms français écrits ici, pour ne pas dépendre de la langue de l'ordinateur
JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet",
        "août", "septembre", "octobre", "novembre", "décembre"]

journal = logging.getLogger("envoi")


# ---------------------------------------------------------------------------
# 2. Lecture du fichier du jour
# ---------------------------------------------------------------------------

def lire_veille(jour):
    """
    Lit le fichier de la veille pour un jour donné (texte AAAA-MM-JJ).
    Renvoie None s'il est absent ou illisible : la veille est alors indisponible.
    """
    chemin = ia.chemin_veille(jour)
    if not chemin.exists():
        journal.warning("Fichier du jour absent : %s", chemin)
        return None
    try:
        return json.loads(chemin.read_text(encoding="utf-8"))
    except ValueError as erreur:
        journal.error("Fichier du jour illisible : %s (%s)", chemin, erreur)
        return None


# ---------------------------------------------------------------------------
# 3. Textes communs aux deux formes du message
# ---------------------------------------------------------------------------

def proteger(texte):
    """Remplace les caractères spéciaux du HTML (<, >, & et guillemets) par leur code."""
    return html.escape(texte)


def titre_du_jour(jour):
    """Transforme 2026-12-22 en « Veille du mardi 22 décembre »."""
    d = date.fromisoformat(jour)
    numero = "1er" if d.day == 1 else d.day
    return f"Veille du {JOURS[d.weekday()]} {numero} {MOIS[d.month - 1]}"


def nombre_articles(articles):
    return f"{len(articles)} article{'s' if len(articles) > 1 else ''}"


def articles_tries(veille):
    """Renvoie les articles dans l'ordre des 7 sujets."""
    ordre = list(collecte.SUJETS)
    return sorted(veille["articles"], key=lambda article: ordre.index(article["sujet"]))


def articles_par_sujet(veille):
    """
    Range les articles par sujet, dans l'ordre des 7 sujets.
    Renvoie un dictionnaire : code du sujet -> liste de ses articles.
    """
    groupes = {}
    for article in articles_tries(veille):
        groupes.setdefault(article["sujet"], []).append(article)
    return groupes


def nom_sujet(cle):
    """Nom du sujet précédé de son emoji."""
    return f"{EMOJIS[cle]} {proteger(collecte.SUJETS[cle])}"


def source_et_etiquette(article):
    """Par exemple : Next · Presse"""
    etiquette = ETIQUETTES.get(article["etiquette"], article["etiquette"])
    return proteger(f"{article['source']} · {etiquette}")


def lien_article(article):
    return f'<a href="{proteger(article["lien"])}">Lire l\'article</a>'


def phrase_sans_article(veille):
    """Renvoie la phrase à envoyer quand il n'y a aucun article, ou None s'il y en a."""
    if veille is None or len(veille["sujets_en_panne"]) == len(collecte.SUJETS):
        return "Veille indisponible aujourd'hui"
    if not veille["articles"]:
        return "Rien de pertinent aujourd'hui"
    return None


def phrase_sujets_en_panne(veille):
    """Renvoie la phrase du bas de message, ou None si elle est inutile."""
    if veille is None:
        return None
    en_panne = veille["sujets_en_panne"]
    # Si tous les sujets sont en panne, « Veille indisponible » suffit
    if not en_panne or len(en_panne) == len(collecte.SUJETS):
        return None
    noms = [collecte.SUJETS[cle] for cle in collecte.SUJETS if cle in en_panne]
    return proteger(f"Sujets non traités aujourd'hui : {', '.join(noms)}")


# ---------------------------------------------------------------------------
# 4. Message enrichi (sendRichMessage)
# ---------------------------------------------------------------------------

def construire_enrichi(veille, jour):
    """
    Construit le message enrichi, en HTML.
    <h1> et <h2> sont de vrais titres, <hr/> est une ligne de séparation entre deux sujets.
    Le nom du sujet n'apparaît qu'une fois, avant ses articles.
    """
    morceaux = []
    phrase = phrase_sans_article(veille)
    if phrase:
        morceaux.append(f"<p>{proteger(phrase)}</p>")
    else:
        morceaux.append(f"<h1>{titre_du_jour(jour)}</h1>")
        morceaux.append(f"<p>{nombre_articles(veille['articles'])}</p>")
        blocs = []  # un bloc par sujet
        for cle, articles in articles_par_sujet(veille).items():
            lignes = [f"<h2><b>{nom_sujet(cle)}</b></h2>"]
            for article in articles:
                lignes.append(f"<p><b>{proteger(article['titre'])}</b></p>")
                lignes.append(f"<p><i>{source_et_etiquette(article)}</i></p>")
                lignes.append(f"<p>{proteger(article['resume'])}</p>")
                lignes.append(f"<p>{lien_article(article)}</p>")
            blocs.append("\n".join(lignes))
        morceaux.append("\n<hr/>\n".join(blocs))

    en_panne = phrase_sujets_en_panne(veille)
    if en_panne:
        morceaux.append(f"<p><i>{en_panne}</i></p>")
    return "\n".join(morceaux)


# ---------------------------------------------------------------------------
# 5. Message classique (sendMessage), utilisé seulement en repli
# ---------------------------------------------------------------------------

def construire_classiques(veille, jour):
    """
    Construit la même veille en HTML classique. Renvoie une liste de messages :
    un seul en général, plusieurs si le texte est trop long (coupé entre deux articles).
    """
    en_panne = phrase_sujets_en_panne(veille)
    fin = f"\n\n<i>{en_panne}</i>" if en_panne else ""

    phrase = phrase_sans_article(veille)
    if phrase:
        return [proteger(phrase) + fin]

    blocs = []        # un bloc par article
    separations = []  # ce qui sépare chaque bloc du précédent
    rappels = []      # ce qu'on écrit avant le bloc si le message est coupé juste avant lui
    for cle, articles in articles_par_sujet(veille).items():
        for position, article in enumerate(articles):
            bloc = "\n".join([
                f"<b>{proteger(article['titre'])}</b>",
                f"<i>{source_et_etiquette(article)}</i>",
                "",
                proteger(article["resume"]),
                "",
                lien_article(article),
            ])
            if position == 0:
                # Premier article du sujet : le nom du sujet est collé à lui
                blocs.append(f"<b>{nom_sujet(cle)}</b>\n\n{bloc}")
                separations.append(SEPARATION_CLASSIQUE)
                rappels.append("")
            else:
                blocs.append(bloc)
                separations.append("\n\n")
                rappels.append(f"<b>{nom_sujet(cle)} (suite)</b>\n\n")
    # L'en-tête reste avec le premier article, et la phrase du bas avec le dernier
    blocs[0] = f"<b>{titre_du_jour(jour)}</b>\n{nombre_articles(veille['articles'])}\n\n{blocs[0]}"
    blocs[-1] += fin

    # Telegram compte sans les balises : compter avec elles laisse une marge
    messages = [blocs[0]]
    for separation, rappel, bloc in zip(separations[1:], rappels[1:], blocs[1:]):
        essai = messages[-1] + separation + bloc
        if len(essai) <= LONGUEUR_MAX_CLASSIQUE:
            messages[-1] = essai
        else:
            messages.append(rappel + bloc)
    return messages


# ---------------------------------------------------------------------------
# 6. Envoi à Telegram
# ---------------------------------------------------------------------------

class ErreurTelegram(RuntimeError):
    """Échec d'une demande à Telegram. code vaut None s'il n'y a pas de code d'erreur HTTP."""
    def __init__(self, code, detail, attente=0):
        super().__init__(f"HTTP {code} : {detail}" if code else detail)
        self.code = code
        self.attente = attente  # secondes d'attente demandées par Telegram (erreur 429)


def appeler_telegram(methode, corps, token):
    """
    Envoie une demande à Telegram. Lève une ErreurTelegram si elle échoue.
    Le token fait partie de l'adresse : il est masqué dans tous les messages d'erreur.
    « from None » évite que l'erreur d'origine, non masquée, soit affichée avec la nôtre.
    """
    def masquer(texte):
        return texte.replace(token, "***")

    try:
        requete = urllib.request.Request(
            f"{URL_TELEGRAM}/bot{token}/{methode}",
            data=json.dumps(corps).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(requete, timeout=DELAI_TELEGRAM_SECONDES) as reponse:
            contenu = json.load(reponse)
        confirme = contenu.get("ok") is True
    except urllib.error.HTTPError as erreur:
        # Telegram explique l'erreur en JSON ; si ce n'est pas lisible, on garde le code seul
        try:
            contenu = json.loads(erreur.read())
            detail = str(contenu.get("description", "sans explication"))
            attente = int(contenu.get("parameters", {}).get("retry_after", 0))
        except Exception:
            detail, attente = "réponse illisible", 0
        raise ErreurTelegram(erreur.code, masquer(detail), attente) from None
    except Exception as erreur:
        # Réseau coupé, délai dépassé, réponse illisible...
        raise ErreurTelegram(None, masquer(f"{type(erreur).__name__} : {erreur}")) from None

    if not confirme:
        raise ErreurTelegram(None, "Telegram n'a pas confirmé la réception")


def envoyer_enrichi(texte, token, chat_id):
    appeler_telegram("sendRichMessage", {
        "chat_id": chat_id,
        "rich_message": {
            "html": texte,
            # Seuls nos liens « Lire l'article » doivent être cliquables
            "skip_entity_detection": True,
        },
    }, token)


def envoyer_classique(texte, token, chat_id):
    appeler_telegram("sendMessage", {
        "chat_id": chat_id,
        "text": texte,
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},  # pas d'aperçu d'image des liens
    }, token)


def envoyer_veille(veille, jour, token, chat_id):
    """
    Envoie la veille, en NB_ESSAIS essais au maximum. Lève une ErreurTelegram si tous échouent.
    Si Telegram refuse le message enrichi, on passe tout de suite au message classique.
    """
    enrichi = construire_enrichi(veille, jour)
    classiques = construire_classiques(veille, jour)
    enrichi_refuse = False
    nb_envoyes = 0  # parties classiques déjà reçues : on ne les renvoie pas à l'essai suivant

    for essai in range(1, NB_ESSAIS + 1):
        try:
            if not enrichi_refuse:
                try:
                    envoyer_enrichi(enrichi, token, chat_id)
                    return
                except ErreurTelegram as erreur:
                    if erreur.code not in CODES_FORMAT_REFUSE:
                        raise  # ce n'est pas un refus du format : on refera un essai
                    journal.warning("Message enrichi refusé (%s) : passage au message classique",
                                    erreur)
                    enrichi_refuse = True

            while nb_envoyes < len(classiques):
                envoyer_classique(classiques[nb_envoyes], token, chat_id)
                nb_envoyes += 1
            return
        except ErreurTelegram as erreur:
            journal.warning("Essai %d/%d échoué -> %s", essai, NB_ESSAIS, erreur)
            if essai == NB_ESSAIS:
                if nb_envoyes:
                    journal.warning("Attention : %d partie(s) sur %d déjà reçue(s) sur Telegram",
                                    nb_envoyes, len(classiques))
                raise
            pause = min(max(PAUSE_SECONDES, erreur.attente), PAUSE_MAX_SECONDES)
            journal.info("Nouvel essai dans %d s", pause)
            time.sleep(pause)


# ---------------------------------------------------------------------------
# 7. Enregistrement après un envoi réussi
# ---------------------------------------------------------------------------

def marquer_envoyee(veille, jour):
    """Ajoute la marque « envoyé », avec la date et l'heure de Paris, au fichier du jour."""
    veille["envoye"] = True
    veille["envoye_le"] = datetime.now(ia.FUSEAU).isoformat(timespec="seconds")
    # On écrit à côté puis on remplace : le fichier n'est jamais à moitié écrit
    chemin = ia.chemin_veille(jour)
    provisoire = chemin.with_suffix(".tmp")
    provisoire.write_text(json.dumps(veille, ensure_ascii=False, indent=2), encoding="utf-8")
    provisoire.replace(chemin)


def noter_deja_vus(articles):
    """Ajoute les articles envoyés à data/deja_vus.json, et oublie ceux de plus de 30 jours."""
    deja_vus = collecte.charger_deja_vus()
    maintenant = datetime.now(timezone.utc).isoformat()
    for article in articles:
        # Même identifiant que collecte.py : le guid, sinon le lien
        deja_vus[article.get("id") or article["lien"]] = maintenant
    collecte.enregistrer_deja_vus(collecte.purger_deja_vus(deja_vus))


# ---------------------------------------------------------------------------
# 8. Aperçu dans le terminal
# ---------------------------------------------------------------------------

def rendre_lisible(texte):
    """
    Transforme le HTML du message en texte lisible dans le terminal.
    On part du vrai message : l'aperçu montre donc bien ce qui serait envoyé.
    """
    # Codes de mise en forme du terminal, inutiles si la sortie va dans un fichier
    couleurs = sys.stdout.isatty()
    gras, italique, normal = ("\033[1m", "\033[3m", "\033[0m") if couleurs else ("", "", "")

    texte = re.sub(r'<a href="([^"]*)">(.*?)</a>', r"\2 -> \1", texte)
    texte = texte.replace("<h1>", f"{gras}# ").replace("</h1>", f"{normal}\n")
    texte = texte.replace("<h2><b>", f"{gras}## ").replace("</b></h2>", f"{normal}\n")
    texte = texte.replace("<hr/>", "─" * 70 + "\n")
    texte = texte.replace("<p>", "").replace("</p>", "\n")
    texte = texte.replace("<b>", gras).replace("</b>", normal)
    texte = texte.replace("<i>", italique).replace("</i>", normal)
    return html.unescape(texte).strip()


def afficher_apercu(veille, jour):
    """Affiche les deux formes du message, sans rien envoyer."""
    print("=" * 70)
    print("APERÇU DU MESSAGE ENRICHI (rien n'est envoyé)")
    print("# = grand titre, ## = titre")
    print("=" * 70)
    print(rendre_lisible(construire_enrichi(veille, jour)))

    messages = construire_classiques(veille, jour)
    for numero, message in enumerate(messages, start=1):
        print()
        print("=" * 70)
        print(f"REPLI, seulement si Telegram refuse le message enrichi ({numero}/{len(messages)})")
        print("=" * 70)
        print(rendre_lisible(message))

    if veille is not None and veille.get("envoye") is True:
        print("\nCette veille est déjà marquée comme envoyée.")


# ---------------------------------------------------------------------------
# Programme principal
# ---------------------------------------------------------------------------

def main():
    analyseur = argparse.ArgumentParser(description="Envoi de la veille du jour sur Telegram.")
    choix = analyseur.add_mutually_exclusive_group()  # une seule option à la fois
    choix.add_argument("--apercu", action="store_true",
                       help="afficher le message sans rien envoyer")
    choix.add_argument("--test", action="store_true",
                       help="envoyer vraiment le message, mais ne rien enregistrer")
    options = analyseur.parse_args()

    jour = ia.jour_de_paris()
    veille = lire_veille(jour)

    if options.apercu:
        afficher_apercu(veille, jour)
        return

    # Protection contre le double envoi (--test envoie quand même, car c'est demandé exprès)
    if not options.test and veille is not None and veille.get("envoye") is True:
        journal.info("Veille déjà envoyée (%s) : rien à faire, arrêt.",
                     veille.get("envoye_le", "heure inconnue"))
        return

    ia.charger_env()
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        journal.error("TELEGRAM_BOT_TOKEN ou TELEGRAM_CHAT_ID absent du fichier .env")
        sys.exit(1)

    try:
        envoyer_veille(veille, jour, token, chat_id)
    except ErreurTelegram:
        journal.error("Envoi impossible après %d essais : rien n'est enregistré", NB_ESSAIS)
        sys.exit(1)
    journal.info("Message envoyé sur Telegram")

    if options.test:
        journal.info("Mode test : rien n'est enregistré")
    elif veille is None:
        journal.info("Pas de fichier du jour lisible : rien à enregistrer")
    else:
        # La marque d'abord : si la suite échoue, on ne risque pas un double envoi
        marquer_envoyee(veille, jour)
        noter_deja_vus(veille["articles"])
        journal.info("Fichier du jour marqué « envoyé », %d article(s) noté(s) dans deja_vus.json",
                     len(veille["articles"]))


if __name__ == "__main__":
    main()
