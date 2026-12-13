# Rebo-scraper: huurwoningen in Utrecht

Een GitHub Action controleert elke minuut of er bij REBO een nieuwe woning in de gemeente Utrecht
(Utrecht, De Meern, Vleuten, Haarzuilens) is
bijgekomen. Zo ja, dan gaat er een mail naar de adressen in het secret `MAIL_TO`.

## Hoe het werkt
- Bron: het CMS van Rebo (`cms.rebogroep.nl`), dezelfde JSON-API waaruit rebogroep.nl zelf het
  huuraanbod laadt. Die draait niet achter Vercel en heeft geen cache, dus de data is live. Er is
  geen Decodo of andere betaalde dienst nodig.
- Elke minuut één klein verzoek (~11 KB): alleen huurwoningen in de plaatsen uit `CITIES`, alleen
  de velden die voor de mail nodig zijn. Een nieuwe woning wordt binnen ~1 minuut gemeld.
- Woningen die al gemeld zijn staan in `seen.json`. De workflow commit dat bestand bij wijzigingen.
  Is een woning >2 uur uit het aanbod verdwenen en komt hij terug, dan volgt opnieuw een mail.
- Eén job draait ~5u45m in een lus en start vlak voor het einde zelf de volgende run.
  De cron is alleen een vangnet. Omdat de repo publiek is, kost dat geen Actions-minuten.

## Secrets (Settings → Secrets and variables → Actions)
| Naam | Waarde |
|---|---|
| `SMTP_USER` | Gmail-adres dat de mail verstuurt |
| `SMTP_PASS` | Gmail app-wachtwoord (Google-account → Beveiliging → App-wachtwoorden) |
| `MAIL_TO` | Ontvangers, gescheiden door een komma |

`DECODO_API_KEY` wordt niet meer gebruikt en mag weg.
Zolang er secrets ontbreken, doet de workflow niets en geeft hij een waarschuwing.
