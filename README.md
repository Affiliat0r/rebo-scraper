# Huurwoningen-scraper Utrecht (Rebo + ikwilhuren.nu)

Een GitHub Action controleert elke minuut of er bij REBO of ikwilhuren.nu (MVGM) een nieuwe woning in de gemeente Utrecht
(Utrecht, De Meern, Vleuten, Haarzuilens) is
bijgekomen. Zo ja, dan gaat er een mail naar de adressen in het secret `MAIL_TO`.

## Hoe het werkt
- Rebo: het CMS van Rebo (`cms.rebogroep.nl`), dezelfde JSON-API waaruit rebogroep.nl zelf het
  huuraanbod laadt. Die draait niet achter Vercel, dus er is geen Decodo of andere betaalde
  dienst nodig. Het CMS bewaart antwoorden per exacte URL, soms urenlang. Daarom krijgt elk verzoek
  een unieke parameter, en telt een antwoord ouder dan 5 minuten als storing.
- Elke minuut één klein verzoek (~11 KB): alleen huurwoningen in de plaatsen uit `CITIES`, alleen
  de velden die voor de mail nodig zijn. Een nieuwe woning wordt binnen ~1 minuut gemeld.
- Woningen die al gemeld zijn staan in `seen.json`. De workflow commit dat bestand bij wijzigingen.
  Is een woning >2 uur uit het aanbod verdwenen en komt hij terug, dan volgt opnieuw een mail.
  Gaat een bekende woning weer naar "Te huur" (bijvoorbeeld na "Onder optie"), dan volgt een mail
  met "(weer beschikbaar)".
- ikwilhuren.nu: geen plaatsfilter via een gewone URL, dus de scraper leest het landelijke aanbod en
  filtert zelf. Nieuwe woningen komen niet altijd op pagina 1. Daarom elke minuut 3 verzoeken: pagina 1,
  pagina 2 of 3 (om en om) en een vangnet dat de rest van het "Te huur"-aanbod afloopt (~20 minuten).
  Live data (Cloudflare cachet die pagina niet). Gemelde woningen staan in `seen_ikwilhuren.json`.
- Werkt een bron een uur lang onafgebroken niet (site onbereikbaar, of opmaak gewijzigd zodat er
  niets meer uit te lezen is), dan komt er één waarschuwingsmail, en een mail zodra hij weer werkt.
- Eén job draait ~5u45m in een lus en start vlak voor het einde zelf de volgende run.
  De cron is alleen een vangnet. Omdat de repo publiek is, kost dat geen Actions-minuten.
- Wordt een run geannuleerd of mislukt hij, dan start de job `herstel` meteen een nieuwe. "Cancel" is dus
  een herstart. Echt stoppen: Actions → deze workflow → "Disable workflow".

## Secrets (Settings → Secrets and variables → Actions)
| Naam | Waarde |
|---|---|
| `SMTP_USER` | Gmail-adres dat de mail verstuurt |
| `SMTP_PASS` | Gmail app-wachtwoord (Google-account → Beveiliging → App-wachtwoorden) |
| `MAIL_TO` | Ontvangers, gescheiden door een komma |

`DECODO_API_KEY` wordt niet meer gebruikt en mag weg.
Zolang er secrets ontbreken, doet de workflow niets en geeft hij een waarschuwing.
