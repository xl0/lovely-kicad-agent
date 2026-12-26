# Data sheets

`kr fetch` prints two paths, the PDF and its text (`=== page N ===` before each page). `kr read` lists those fetched before.

## Where from

`kr fetch` says what it is, a program. Each site was asked once that way in December 2026. **A refusal is an answer**: say so and go to the next kind, not a second time
to the same site, and not in a browser's name or by any other disguise.

| Answered | How to find the address |
|---|---|
| TI | `https://www.ti.com/lit/ds/symlink/PART.pdf`, without the letters for package and reel |
| LCSC | `kr fetch C401039`, for any part that has an order number there, whoever makes it |
| ST | `https://www.st.com/resource/en/datasheet/PART.pdf` |
| NXP | `https://www.nxp.com/docs/en/data-sheet/PART.pdf` |
| onsemi | `https://www.onsemi.com/pdf/datasheet/PART-d.pdf` |
| Microchip, Diodes, Infineon, Vishay, Espressif, Raspberry Pi, Winbond, Kingbright | search the part number, take the address of the PDF |
| Adafruit's copies (`cdn-shop.adafruit.com/datasheets/`) | the same |

Refused, or sent nothing: analog.com (also for Linear and Maxim), we-online.com, mouser.com, farnell.com, alldatasheet.com. docs.nordicsemi.com gives a page that only a browser can show.
For parts of these makers take the part number to a distributor that answers, or ask the person for the sheet; with neither, the part goes under "Not checked".
Look whether a copy is of the same revision and part.

## Scans, and pinouts that are drawings

    pdftoppm -r 110 -f 4 -l 5 -png sheet.pdf page        # pages 4 and 5 as page-4.png, page-5.png: look at them

`kr fetch` says when a PDF has no text. `kr pins` names the pages it used and prints this command for them.

## When `kr pins` misreads

It says how many pins agree, and of the others `DIFFERS` with the line it read, or `READ YOURSELF`. A `DIFFERS` is a finding only after you saw that line on the page. Tables with
several packages, drawings of several packages on one page, and three tables side by side confuse it:

    kr pins U3 sheet.pdf --pages 5                       # only this page
    kr pins U3 sheet.pdf --column 2                      # the second column of numbers is the package that is fitted
    kr pins U3 table.txt --typed                         # a table you typed from the page, one pin in a line: "5 SDA", "1,4 GND", "9-12 VOUT"

Type what stands on the page, not what the symbol has. Units of one symbol may go without their number: `1IN+` in the table is `IN+` in the symbol.
