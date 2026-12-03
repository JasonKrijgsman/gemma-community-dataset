# Privacy notice

This notice covers the Gemma 4 agent community dataset: the contributions people send, the
private reports, the share cards and the public dataset built from them.

## Who is responsible

Jason Krijgsman, a private individual in the Netherlands, curates the dataset.
Contact: contact@jasonkrijgsman.com (Kaggle: jasonkrijgsman).

## What you send and why

| What | Why | Basis |
| --- | --- | --- |
| Your contribution: runs, traces, patches, tasks, packages, adapters, notes, upload list | To check it, regrade it and build the dataset | Legitimate interest in an open research dataset |
| Your Kaggle username and the name you give for credit | To credit you on the dataset page, cards and in the citation | Your consent |
| Your affiliation and a contact address, if you give them | To reach you about co-authorship of the dataset paper | Your consent |
| Your yes to public counts from competition-task attempts | To show those numbers on your card | Your consent |

`pack.py` removes secrets, home folder names, e-mail addresses, public IP addresses and your
user and machine names from logs and traces before upload. Repository code inside your runs
can still hold other people's names or addresses from that code.

If you use a coding agent to pack your work, that agent's vendor processes the files the agent
reads, under your own agreement with that vendor. Run `python pack.py` yourself if you prefer.

## Who receives it

- Kaggle (Google): your private dataset lives in your own Kaggle account, shared with the curator.
- The curator's own machines and storage, and rented cloud machines used only to regrade.
- Hugging Face and Kaggle: the public dataset, cards and contributor list, only for material
  that passed the checks and that you agreed to make public.
- GitHub: the tools only. No contributed data goes there.

Private material is never sent to AI services by the curator for processing.

## How long

- Private contributions: until 31 December 2028, then deleted, unless you ask earlier.
- Contact details: until the dataset paper is published, then deleted.
- Public material: as long as the public dataset exists.

## Your rights

You may ask to see, correct or delete your data, or withdraw a consent, by writing to the
contact address. The curator answers within one month. Deleting your own Kaggle dataset stops
future collection; ask the curator to delete the copies he holds as well.

Published copies cannot be recalled: once material is in a public release, others may already
have downloaded it. That is why nothing becomes public without the checks and your agreement.

You may also complain to the Dutch data protection authority, the Autoriteit Persoonsgegevens
(autoriteitpersoonsgegevens.nl).

## If something goes wrong

If personal data leaks, the curator removes it where he can, tells the people affected, and
reports it to the Autoriteit Persoonsgegevens within 72 hours when the leak carries a risk.

Last updated: 3 December 2026.
