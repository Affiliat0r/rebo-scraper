# Rebo-scraper: huurwoningen in Utrecht

Een GitHub Action controleert elke minuut of er bij REBO een nieuwe woning in de gemeente Utrecht
(Utrecht, De Meern, Vleuten, Haarzuilens) is
bijgekomen. Zo ja, dan gaat er een mail naar de adressen in het secret `MAIL_TO`.

## Hoe het werkt
- Elke minuut één verzoek via de Decodo Web Data API naar de sitemap van rebogroep.nl.
  Elke woning staat daarin als `/aanbod/...-<postcode>-<plaats>`, dus filteren op Utrecht kan
  zonder JavaScript-rendering. Dat is snel (1–5 s) en goedkoop.
- Alleen bij een nieuwe URL wordt de woningpagina opgehaald (prijs, status, huur of koop).
- Woningen die al gemeld zijn staan in `seen.json`. De workflow commit dat bestand bij wijzigingen.
- Eén job draait ~5u45m in een lus. De cron (elke 5 min) zet steeds de volgende run klaar.
  Omdat de repo publiek is, kost dat geen Actions-minuten.

## Secrets (Settings → Secrets and variables → Actions)
| Naam | Waarde |
|---|---|
| `DECODO_API_KEY` | API key uit Decodo → Web Data API (Playground, rechtsboven) |
| `SMTP_USER` | Gmail-adres dat de mail verstuurt |
| `SMTP_PASS` | Gmail app-wachtwoord (Google-account → Beveiliging → App-wachtwoorden) |
| `MAIL_TO` | Ontvangers, gescheiden door een komma |

Zolang er secrets ontbreken, doet de workflow niets en geeft hij een waarschuwing.
