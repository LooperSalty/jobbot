---
name: relances
description: Planifier, écrire ou corriger les relances de candidatures (offre, candidature spontanée, après un entretien). À utiliser pour « relance », « pas de réponse », « quand relancer », « écris un mail de relance », ou avant de changer src/jobbot/followup.py ou les réglages followup.
---

# Relances de candidatures

Source détaillée : `docs/research/email-sending-inbox.md` (§1, §6.7, §6.11). Code : `src/jobbot/followup.py`.

## Quand

| Situation | 1re relance | 2e et dernière |
|---|---|---|
| Réponse à une offre | 7 à 10 jours ouvrés | 8 à 10 jours ouvrés après |
| Candidature spontanée | 10 à 15 jours | 10 jours ouvrés après |
| Après un entretien | date annoncée + 2 jours ouvrés, sinon 5 à 7 jours ouvrés | aucune |

- Deux relances au plus, puis on classe sans réponse.
- Du mardi au jeudi matin de préférence ; éviter le vendredi après-midi et le lundi matin.
- jobbot : `followup.first_after_days: 7`, `second_after_days: 8`, `max_followups: 2`, 10 relances par jour au plus.

## Ne jamais relancer

- Après une réponse humaine, un refus, un « STOP » ou une adresse en erreur.
- Avant la date de retour donnée par un message d'absence : attendre cette date + 2 jours ouvrés.
- Une autre personne de l'entreprise le même jour. Si le recruteur donne un contact, on écrit à ce contact (jobbot le
  fait seul, `src/jobbot/mail/redirect.py`) et on ne relance plus l'ancien.

## Comment écrire

- Répondre dans le même fil (« Re: »), pour que le premier message soit sous les yeux du recruteur.
- 60 à 120 mots : rappel du poste et de la date, un élément nouveau et vrai, une question simple.
- Joindre à nouveau le CV à la première relance seulement.
- Pas de reproche, pas d'urgence inventée, pas de « je me permets de revenir vers vous » en boucle.

```
Bonjour {civilité nom},

Je vous ai écrit le {date} pour le poste de {intitulé}. {Une phrase : ce que j'apporte pour ce poste précis.}

Ma candidature est-elle toujours à l'étude ? Je suis disponible pour un échange {créneaux réels}.

Bien cordialement,
{prénom nom} — {téléphone}
```

Dernière relance : dire que c'est la dernière, et rester disponible. Remplacer chaque accolade avant l'envoi.

## Mesurer

Comparer les réponses avant et après chaque relance (table `events` : `followup_sent`, `reply`, `interview`, `rejected`).
Beaucoup de relances sans réponse : revoir le ciblage et le premier message, pas le nombre de relances.
