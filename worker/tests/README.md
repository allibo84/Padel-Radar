# Vérité terrain et évaluation

Fichiers
- `verite_terrain_aiball.json` : vidéo AIBall de 20 min (`output_video (1).mp4`).
  Il contient 162 instants et 588 joueurs repérés à la main, chacun décrit par sa tenue (A, B, C, D).
  - Série `toutes_les_10s` : une image toutes les 10 s.
  - Série `serre_passages_delicats` : 1:46-2:09, 10:31-11:28 et 18:08-18:38. Elle a été annotée après coup et sert de contrôle indépendant.
- `verite_terrain_3c4b.json` : match test 3c4bf671 (35306.mp4, 5 min), 29 instants, 104 joueurs.
- `evaluer.py` : compare un `positions.csv` à une vérité terrain.

Les deux vidéos sont des montages AIBall : coupures avec fondu au noir toutes les 20 s environ, et les équipes changent de côté d'un clip à l'autre.

Utilisation

    .venv\Scripts\python.exe tests\evaluer.py DOSSIER_RESULTATS
    .venv\Scripts\python.exe tests\evaluer.py DOSSIER_RESULTATS --vt tests\verite_terrain_3c4b.json

Mesures
- `couverture` : part des joueurs annotés qui ont un J1..J4 à leur place.
- `identite` : part des joueurs suivis par le bon J. La correspondance J vers personne est fixée une seule fois pour tout le match.
- `equipe` : part des joueurs suivis par un J de la bonne équipe.
- `melanges` : nombre de fois où une personne change de J entre deux instants annotés.

Résultats (nuit du 17 au 18/12/2026)

| Vidéo | Avant (suivi v2) | Après (coupures + apparence OSNet) |
|---|---|---|
| AIBall 20 min, bon joueur | 38 % (64 mélanges) | 94,7 % (0 mélange) |
| AIBall, série serrée indépendante | 38 % | 95,4 % |
| Match test 3c4b, bon joueur | 44 % (25 mélanges) | 93,3 % (0 mélange) |

Le reste jusqu'à 100 % correspond à des joueurs non suivis (fondus, joueurs coupés par le bord de l'image). Il n'y a plus d'erreur de nom.

Limites
- Les positions annotées sont celles des boîtes YOLO, donc l'erreur de position mesure surtout les erreurs d'attribution, pas la précision de la calibration.
- Les frappes ne sont pas encore annotées (pas de précision/rappel des frappes).
