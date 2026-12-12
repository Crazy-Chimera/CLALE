# Výchozí protokol práce s kódem CLALE

Tento dokument je výchozí pracovní protokol pro změny v repozitáři. Kód je výsledkem ověřeného procesu; při každé změně postupuj po malých, srozumitelných iteracích.

## 1. Kontext před změnou

Než začneš upravovat kód, ujasni si:
- **Záměr:** jaký problém změna řeší a co je její požadovaný výsledek.
- **Architekturu:** dotčené moduly, jejich rozhraní, datové toky a invarianty.
- **Konvence:** používaný jazyk, styl, závislosti, pomocné funkce a existující vzory.
- **Verifikaci:** relevantní testy, kontrolní příkazy a kritéria úspěchu.

Nejdřív prohlédni příslušný kód a dokumentaci. Zachovávej veřejná rozhraní, typy, hranice modulů a existující chování, pokud zadání výslovně nepožaduje změnu.

## 2. Iterativní realizace

Pracuj po modulech a změnu drž v nejmenším rozsahu, který plně řeší zadání. Před implementací si stanov kontrakt: účel, vstupy, výstupy, chybové stavy a omezení. Když je požadavek nejednoznačný a existuje více podstatně odlišných řešení, vyžádej si upřesnění; jinak zvol nejjednodušší řešení odpovídající zavedeným vzorům.

Po implementaci kód zkontroluj, doplň nebo uprav cílené testy a spusť nejmenší relevantní sadu. U změn napříč moduly ověř také jejich integraci; u větší změny rozšiř ověření podle potřeby. Oprav zjištěné problémy a opakuj ověřování. Testy jsou specifikací chování i ochranou před regresí.

## 3. Zásady CLALE

- Nikdy neobcházej validaci, historii, provenienci, důkazy ani autorizační a regulatorní kontroly.
- Používej stávající pomocné funkce, testovací vzory a závislosti; nepřidávej zbytečnou složitost.
- Nepřidávej skrytou síťovou aktivitu, blockchainové zápisy ani externí akce bez výslovného schválení.
- IZO metadata jsou auditní data, nikoli náhrada testů, kontroly kódu nebo lidského rozhodnutí.
- Aktualizuj související dokumentaci. Příklady použití udržuj jednoduché a reprodukovatelné.
- Nasazení, produkční změny a jiné nevratné či externí akce prováděj pouze na výslovnou žádost a po ověření CI/CD a prostředí.

## 4. Výstup a učení

Udržuj řešení i vysvětlení stručné a ověřitelné. Uveď, co se změnilo a které kontroly byly skutečně spuštěny; nikdy netvrď, že kontrola prošla, pokud nebyla provedena. Pokud je práce rozdělena do samostatných etap vyžadujících schválení, po dokončení etapy zastav a vyžádej si souhlas s pokračováním. Při běžné změně dokonči implementaci i ověření v rámci zadání.

Po každé změně zvaž, co lze zjednodušit a jaké poučení má smysl promítnout do další iterace. Preferuj minimální řešení, důslednou verifikaci a čitelný kód.