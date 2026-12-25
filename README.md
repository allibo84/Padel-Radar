# Padel Analyse

Analyse de matchs de padel filmés au téléphone : position des joueurs, distance parcourue,
temps par zone (volée / transition / fond), placement des équipes et cartes de chaleur.

```
Téléphone ──(appli Google Drive)──> Drive « Padel/a-analyser »
                                         │ (Google Drive pour ordinateur)
                                         ▼
                              PC : worker.py + carte graphique
                                         │ résultats (quelques Mo)
                                         ▼
                                     Supabase  <──  Page web (GitHub Pages)
```

## Contenu

| Dossier | Rôle |
|---|---|
| `supabase/schema.sql` | Table `padel_matches`, sécurité (RLS) et stockage `padel` |
| `worker/` | Programme qui tourne sur le PC : récupère les vidéos, analyse, envoie les résultats |
| `docs/` | Page web (GitHub Pages) : connexion, calibration au doigt, résultats |

## Mise en place (une seule fois)

### 1. Supabase
Le projet Supabase **Padel Radar** (`pkjehuawsdqznjixnkeo`, région Paris) est déjà créé et
le schéma `supabase/schema.sql` y est appliqué. URL : `https://pkjehuawsdqznjixnkeo.supabase.co`.
Il reste à faire dans le tableau de bord :
1. **Authentication → Users → Add user** : crée ton compte (e-mail + mot de passe). Copie son **UID**.
2. **Authentication → Sign In / Providers** : désactive les nouvelles inscriptions.
3. **Project Settings → API Keys → Legacy API Keys** : copie la clé **service_role** pour le `.env` du PC.

(Pour un autre projet : SQL Editor → colle `supabase/schema.sql` → Run.)

### 2. Page web (GitHub)
1. `docs/config.js` contient déjà l'URL et la clé publique **publishable** (jamais la service_role).
2. Envoie le dépôt sur GitHub (dépôt `padel-analyse`).
3. **Settings → Pages** : *Deploy from a branch*, branche `main`, dossier `/docs`.
4. La page est en ligne à `https://<ton-compte>.github.io/padel-analyse/`.
   Sur le téléphone : Partager → *Sur l'écran d'accueil* pour l'avoir comme une appli.

### 3. PC (Windows)
1. Installe **Google Drive pour ordinateur** et crée dans Drive le dossier `Padel/a-analyser`.
   Note son chemin local (souvent `G:\Mon Drive\Padel\a-analyser`).
2. Installe Python 3.11 ou 3.12, puis PyTorch **avec CUDA** depuis https://pytorch.org.
3. Dans `worker/` :
   ```
   pip install -r requirements.txt
   copy .env.example .env      (puis remplis SUPABASE_SERVICE_KEY, PADEL_OWNER_ID et les dossiers)
   python worker.py
   ```
4. Démarrage automatique : crée `padel.bat` contenant
   `cd /d C:\chemin\padel-analyse\worker && python worker.py`
   et place-le dans le dossier ouvert par `Win + R` → `shell:startup`.
5. Désactive la mise en veille du PC quand il est branché.

## Utilisation
1. Filme le match : téléphone sur trépied, en hauteur, au centre derrière la vitre du fond,
   en paysage, 1080p 60 i/s.
2. Envoie la vidéo dans `Padel/a-analyser` avec l'appli Google Drive.
3. Quelques minutes plus tard, le match apparaît sur la page avec le statut **À calibrer**.
   Touche les 4 coins du sol dans l'ordre (ou reprends la dernière calibration si le téléphone
   était au même endroit), puis valide.
4. Le PC lance l'analyse ; la progression s'affiche sur la page. Le résultat apparaît en **Terminé**.

## Bon à savoir
- La vidéo est retirée de Drive dès que le PC l'a copiée. Drive la garde 30 jours dans sa
  corbeille, et la corbeille compte dans tes 15 Go : vide-la de temps en temps.
- Après analyse, la vidéo est rangée dans `PADEL_ARCHIVE` (hors Drive) ou supprimée si ce
  réglage est vide. Garde-la si tu veux pouvoir refaire une calibration plus tard.
- Si le PC s'éteint pendant une analyse, elle repart du début au redémarrage du worker.
- Journal du worker : `PADEL_WORK\worker.log`.
- Test manuel sans Supabase : `python padel_tracker.py match.mp4 --max-seconds 60 --annotate`.

## Deux téléphones

Un téléphone derrière chaque fond, au centre et en hauteur. Chaque vidéo est envoyée et calibrée
séparément, vue depuis son propre téléphone (ne pas réutiliser la calibration de l'autre).
Quand les deux analyses sont finies, `worker/deux_cameras.py` reconnaît les deux vidéos au son,
les cale dans le temps et fusionne les positions. La page affiche alors un seul match.

- Il faut `ffmpeg` et `ffprobe` dans le PATH du PC, et du son dans les deux vidéos.
- Les analyses de chaque téléphone restent dans `PADEL_WORK/resultats`, la fusion dans `<id>_deux`.
- `PADEL_DEUX_CAMERAS=0` dans `.env` désactive la fusion.
- Test : `python worker/tests/test_deux_cameras.py`
