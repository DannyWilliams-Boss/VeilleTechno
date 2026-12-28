# VeilleTechno

Chaque matin, je reçois sur Telegram quelques articles sur l'informatique, choisis par une IA et résumés en français.

J'ai créé ce projet pour suivre des sujets qui me tiennent à cœur, sans devoir faire le tour de tous les sites. Il tourne tout seul, même quand mon ordinateur est éteint, et il ne me coûte rien.

## Ce que je suis

- La souveraineté numérique
- Les réseaux et Internet
- L'open source en entreprise
- L'impact environnemental de l'IA
- L'IA et les métiers de l'informatique
- La cybersécurité
- Les avancées de l'IA

Je reçois jusqu'à **5 articles en cybersécurité** et **1 pour chacun des autres sujets**. Le résumé me permet de décider vite lesquels lire.

## Comment ça marche

1. À 5 h 07, cron-job.org demande à GitHub Actions de lancer la veille.
2. `collecte.py` lit les flux RSS des sites que j'ai choisis et garde les articles de moins de 48 heures.
3. `ia.py` demande à Gemini de choisir et de résumer les articles, sujet par sujet. Si Gemini ne répond pas, Groq prend le relais.
4. `envoi.py` m'envoie le résultat sur Telegram.
5. Les articles envoyés sont notés dans `data/`, pour ne pas les recevoir deux fois.

## Le problème qui m'a le plus appris

Au début, c'est GitHub qui lançait la veille à heure fixe. Le premier matin, elle est partie à 12 h 27 au lieu de 5 h 07.

Mon code n'était pas en cause : lancé à la main, tout marchait. En cherchant sur le forum de GitHub, j'ai vu que d'autres personnes avaient les mêmes retards. J'ai donc confié le lancement à cron-job.org et gardé l'horaire de GitHub en secours. Si les deux se déclenchent, le second voit que la veille est déjà partie et s'arrête.

## Les limites

- L'IA lit le titre et la description de l'article, pas l'article entier. Le résumé m'aide à décider quoi lire, il ne remplace pas la lecture.
- La sélection dépend des sites que j'ai choisis. Je continue de les ajuster.

## Avec quoi c'est fait

Python, les API de Gemini, Groq et Telegram, GitHub Actions et cron-job.org.

Le code a été généré avec Claude Code, à partir de mes choix, et testé par moi à chaque étape.

## L'essayer

Il faut Linux, Python 3.13, une clé Gemini, une clé Groq et un bot Telegram.

```bash
git clone https://github.com/DannyWilliams-Boss/VeilleTechno.git
cd VeilleTechno
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
rm data/*.json            # efface ma mémoire, pour partir de zéro
```

Remplissez `.env` avec vos clés, puis :

```bash
python ia.py              # choisit et résume les articles
python envoi.py --apercu  # montre le message sans l'envoyer
python envoi.py           # envoie le message sur Telegram
```

Les clés restent dans `.env`, que Git ignore. Sur GitHub, elles sont rangées dans les GitHub Secrets.

## En savoir plus

La documentation technique, avec les schémas et mes choix expliqués, est sur [mon profil LinkedIn](https://www.linkedin.com/in/bezzinedria/).

Projet sous [licence MIT](LICENSE).
