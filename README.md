# VeilleTechno

Chaque matin, ce projet sélectionne automatiquement des articles sur l'informatique à l'aide d'une IA, les résume en français et me les envoie sur Telegram.

Je l'ai créé pour suivre des sujets qui me tiennent à cœur et me tenir au courant des avancées dans ces domaines.

## Les sujets suivis

- Souveraineté numérique
- IPv6 en France
- Open source en entreprise
- Impact environnemental de l'IA
- IA et métiers de l'informatique
- IA et cybersécurité
- Avancées majeures de l'IA

## Comment ça marche

1. **Lancement** : GitHub Actions démarre le programme chaque matin.
2. **Collecte** : `collecte.py` lit les flux RSS des sources listées dans `sources.yaml` et garde les articles récents.
3. **Tri et résumé** : pour chaque sujet, `ia.py` demande à une IA de choisir au plus un article, en fonction de critères prédéfinis, et de le résumer en français. Si Gemini ne répond pas, Groq prend le relais.
4. **Envoi** : `envoi.py` envoie la sélection sur Telegram, avec le lien et le type de chaque source (institution, presse ou source engagée).
5. **Mémoire** : les articles envoyés sont enregistrés dans le dossier `data/`, pour ne pas les recevoir deux fois.

Si aucun article d'aucun sujet n'est retenu ce jour-là, le message me l'indique. En cas de panne, je suis prévenu par Telegram ou par un e-mail de GitHub, selon l'origine du problème.

**Limite connue** : l'IA résume à partir du titre et de la description fournis par le flux RSS, pas de l'article complet. Le lien permet de lire l'original.

## Technologies

- **Python**, avec `feedparser` (lecture des flux RSS) et `PyYAML` (lecture de la liste des sources)
- **API Gemini** et **API Groq** pour le tri et les résumés
- **API Telegram** pour l'envoi
- **GitHub Actions** pour l'automatisation
- Code généré avec **Claude Code**, à partir de mes choix, et testé par moi à chaque étape

## Installation

Il faut Python 3.13, une clé Gemini, une clé Groq et un bot Telegram. Commandes pour Linux :

```bash
git clone https://github.com/DannyWilliams-Boss/VeilleTechno.git
cd VeilleTechno
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Remplir ensuite `.env` avec ses propres clés, puis lancer :

```bash
python ia.py              # choisit et résume les articles
python envoi.py --apercu  # affiche le message sans l'envoyer
python envoi.py           # envoie le message sur Telegram
```

## Protection des clés

- **Sur mon ordinateur**, les clés sont dans un fichier `.env`, que Git ignore.
- **Sur GitHub**, elles sont dans les GitHub Secrets, qui sont chiffrés.
- Sur GitHub, chaque script reçoit seulement les clés dont il a besoin.
- L'automatisation se lance uniquement à heure fixe ou à la main : une modification proposée par quelqu'un d'autre ne peut pas la déclencher.

## Licence

Projet sous licence MIT, voir le fichier [LICENSE](LICENSE).
