# Rebo-scraper: huurwoningen in Utrecht

Een GitHub Action controleert elke minuut of er bij REBO een nieuwe woning in de gemeente Utrecht
(Utrecht, De Meern, Vleuten, Haarzuilens) is
bijgekomen. Zo ja, dan gaat er een mail naar de adressen in het secret `MAIL_TO`.

## Hoe het werkt
- De scraper haalt via de Decodo Web Data API de sitemap van rebogroep.nl op. Elke woning
  staat daarin als `/aanbod/...-<postcode>-<plaats>`, dus filteren op plaats kan zonder
  JavaScript-rendering. Dat is snel (1–5 s) en goedkoop.
- Rebo zet woningen online via een synchronisatie om :00, :15, :30 en :45 (alle
  `lastmod`-tijden in de sitemap vallen daarop). De scraper kijkt daarom 1x per kwartier, 2 min
  erna (:02, :17, :32, :47); 's nachts van 01:00 tot 07:00 alleen om :02. Dat zijn 78
  Decodo-verzoeken per dag (~2.350 per maand). Aan te passen met `CHECK_MINUTES`,
  `NIGHT_FROM` en `NIGHT_TO` in de workflow.
- Alleen bij een nieuwe URL wordt de woningpagina opgehaald (prijs, status, huur of koop).
- Woningen die al gemeld zijn staan in `seen.json`. De workflow commit dat bestand bij wijzigingen.
  Is een woning >2 uur van de site verdwenen en komt hij terug, dan volgt opnieuw een mail.
- Eén job draait ~5u45m in een lus en start vlak voor het einde zelf de volgende run.
  De cron is alleen een vangnet. Omdat de repo publiek is, kost dat geen Actions-minuten.

## Secrets (Settings → Secrets and variables → Actions)
| Naam | Waarde |
|---|---|
| `DECODO_API_KEY` | API key uit Decodo → Web Data API (Playground, rechtsboven) |
| `SMTP_USER` | Gmail-adres dat de mail verstuurt |
| `SMTP_PASS` | Gmail app-wachtwoord (Google-account → Beveiliging → App-wachtwoorden) |
| `MAIL_TO` | Ontvangers, gescheiden door een komma |

Zolang er secrets ontbreken, doet de workflow niets en geeft hij een waarschuwing.
