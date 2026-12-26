---
name: cv-ats
description: Écrire, relire ou noter un CV (et sa lettre) pour les logiciels de recrutement (ATS), pour un emploi, une alternance ou un stage. À utiliser pour « améliore mon CV », « score ATS », « adapte le CV à cette offre », « pourquoi mon CV ne passe pas », ou avant de changer la génération des documents de jobbot (src/jobbot/documents, src/jobbot/matching/ats.py).
---

# CV compatible ATS

Source détaillée : `docs/research/ats-and-documents.md` (formule §6.3, lettre §6.6, formats §2.2). Aucun éditeur d'ATS ne
publie sa formule : le score de jobbot est une estimation, jamais une garantie. Dis-le quand tu donnes une note.

## Règle absolue

Rien n'est inventé. Le profil (`config/profile.yaml`) est la seule source : on peut réordonner, reformuler et reprendre
l'orthographe de l'annonce, pas ajouter une compétence, un chiffre, un diplôme ou une durée. Un mot-clé absent du
profil se signale à la personne, il ne s'écrit pas. Texte caché, blanc ou minuscule : interdit, les ATS le détectent.

## Forme

- Une colonne, sans tableau, zone de texte, icône ni jauge de niveau.
- Coordonnées dans le corps de la page, jamais dans l'en-tête ou le pied de page.
- Titres classiques : Profil, Expérience professionnelle, Formation, Compétences, Projets, Langues.
- Arial ou Calibri, 10 à 12 pt. Dates homogènes (« Septembre 2023 – Juin 2026 » ou MM/AAAA).
- Une page pour un profil débutant. Fichier de 2 Mo au plus (1 Mo sur Taleo).
- PDF avec du vrai texte ; DOCX pour Taleo, SuccessFactors ou si le formulaire demande Word.

## Fond

1. Relever dans l'annonce l'intitulé, les compétences techniques, le diplôme et le contrat.
2. Reprendre l'intitulé du poste dans le titre du CV s'il correspond au profil.
3. Écrire les compétences vraies avec les mots de l'annonce, sigle et forme longue (« CI/CD, intégration continue »).
4. Prouver chaque compétence clé dans une expérience ou un projet : action, technologie, résultat vérifiable.
5. Mettre en premier ce qui répond à l'annonce, retirer ce qui n'aide pas.

| Critère (`CV_WEIGHTS`, `src/jobbot/matching/ats.py`) | Poids |
|---|---|
| Mots-clés de l'annonce, surtout techniques | 60 % |
| Intitulé du poste | 15 % |
| Rubriques attendues | 15 % |
| Format et lisibilité | 10 % |

Viser 80 et s'arrêter vers 85-90 : au-delà, on empile des mots-clés. Sous 60, l'offre ne correspond sans doute pas.

## Selon le contrat

- **Alternance** : diplôme préparé, date de début, durée et rythme, dès le titre ou le profil.
- **Stage** : dates, durée, école, mention « convention de stage », projets avant les petits emplois.
- **CDI / CDD** : disponibilité ; aucune mention d'alternance.

## Vérifier

- Extraire le texte du PDF et le relire : ordre, coordonnées et accents corrects.
- `jobbot prepare` affiche le score ATS du CV et de la lettre ; `truth_warnings` doit être vide.
- Après un envoi sur un ATS qui préremplit les champs, contrôler ce qu'il a lu.
