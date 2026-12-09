/**
 * <EVENT> — repoint the AI Input workbook from <PREVIOUS EVENT> sources to <EVENT> sources.
 *
 * Paste into a standalone script.google.com project and run repoint<EVENT>().
 * Run with DRY_RUN = true first (logs every change, writes nothing), then set
 * DRY_RUN = false and run again.
 *
 * AFTER the live run: open the AI Input sheet — the re-pointed IMPORTRANGE cells
 * will show #REF! "You need to connect these sheets". Click each one and press
 * "Allow access" (Referee!D1, Fitness Live!A2, and any Games Day tab cell).
 * One allow per source spreadsheet is enough.
 *
 * What it changes (and nothing else):
 *   SOURCE - UPDATE  B3  -> Tournament_information_<EVENT> URL   (games + referee source)
 *                    B4  -> "Tournament_information_<EVENT>"     (label)
 *                    B10 -> Coaching appointments_<EVENT> URL    (coach source)
 *                    B11 -> "Coaching appointments_<EVENT>"      (label)
 *                    A1  -> "<EVENT> AI Input Workbook"          (label)
 *   Referee          D1  -> IMPORTRANGE re-pointed to the <EVENT> tournament sheet
 *   Fitness Live     A2  -> IMPORTRANGE re-pointed to "Cooper Test - <EVENT> (Responses)"
 *   Scheduler Settings   -> "Lock completed days" value cleared (was 1,2,3,4 from <PREVIOUS EVENT>)
 *   Conflicts of Interest  -> <PREVIOUS EVENT> data rows cleared (A2:D27, header kept)
 *   Ref Unavailable Games  -> <PREVIOUS EVENT> data rows cleared (A2:C23, header kept)
 *
 * NOT changed (review by hand for <EVENT>):
 *   - Coaches list in Coaching appointments_<EVENT> (currently empty — fill it)
 *   - Max tournament game-count variation (currently 1; <PREVIOUS EVENT> default was 2)
 */

var DRY_RUN = true;

// ── <EVENT> IDs ──────────────────────────────────────────────────────────────
var AI_INPUT_ID    = '<AI INPUT SHEET ID>'; // AI Input - ... <EVENT> Linked
var TOURNAMENT_ID  = '<TOURNAMENT INFORMATION SHEET ID>'; // Tournament_information_<EVENT>
var COACH_ID       = '<COACHING APPOINTMENTS SHEET ID>'; // Coaching appointments_<EVENT>
var COOPER_ID      = '<COOPER RESPONSES SHEET ID>'; // Cooper Test - <EVENT> (Responses)

var TOURNAMENT_URL = 'https://docs.google.com/spreadsheets/d/' + TOURNAMENT_ID;
var COACH_URL      = 'https://docs.google.com/spreadsheets/d/' + COACH_ID;

function repoint<EVENT>() {
  var ss = SpreadsheetApp.openById(AI_INPUT_ID);
  var changes = [];

  function setValue(sheetName, a1, value) {
    var cur = ss.getSheetByName(sheetName).getRange(a1).getValue();
    changes.push([sheetName + '!' + a1, cur, value]);
    if (!DRY_RUN) ss.getSheetByName(sheetName).getRange(a1).setValue(value);
  }
  function setFormula(sheetName, a1, formula) {
    var cur = ss.getSheetByName(sheetName).getRange(a1).getFormula();
    changes.push([sheetName + '!' + a1, cur, formula]);
    if (!DRY_RUN) ss.getSheetByName(sheetName).getRange(a1).setFormula(formula);
  }

  // 1. SOURCE - UPDATE: the two source URLs every INDEX(IMPORTRANGE(...)) reads.
  setValue('SOURCE - UPDATE', 'A1',  '<EVENT> AI Input Workbook');
  setValue('SOURCE - UPDATE', 'B3',  TOURNAMENT_URL);
  setValue('SOURCE - UPDATE', 'B4',  'Tournament_information_<EVENT>');
  setValue('SOURCE - UPDATE', 'B10', COACH_URL);
  setValue('SOURCE - UPDATE', 'B11', 'Coaching appointments_<EVENT>');

  // 2. Referee!D1 — hard-coded IMPORTRANGE (access-priming cell for the source).
  setFormula('Referee', 'D1',
    '=IFERROR(IMPORTRANGE("' + TOURNAMENT_ID + '","Referees!A1"),"#REF!")');

  // 3. Fitness Live!A2 — Cooper form responses, newest first.
  //    Same A2:D300 range as <PREVIOUS EVENT>. NOTE: the <EVENT> form has distance in
  //    column C and Gender in column D (<PREVIOUS EVENT> had category in D) — cosmetic
  //    here, the build reads fitness from fitness_source.csv, not this tab.
  setFormula('Fitness Live', 'A2',
    '=IFERROR(SORT(IMPORTRANGE("' + COOPER_ID + '","\'Form responses 1\'!A2:D300"),1,FALSE),"#REF!")');

  // 4. Scheduler Settings — clear the <PREVIOUS EVENT> leftover "Lock completed days".
  var st = ss.getSheetByName('Scheduler Settings');
  var vals = st.getRange('A1:A20').getValues();
  for (var r = 0; r < vals.length; r++) {
    if (String(vals[r][0]).trim().toLowerCase() === 'lock completed days') {
      var a1 = 'B' + (r + 1);
      changes.push(['Scheduler Settings!' + a1, st.getRange(a1).getValue(), '(cleared)']);
      if (!DRY_RUN) st.getRange(a1).clearContent();
      break;
    }
  }

  // 5. Clear leftover <PREVIOUS EVENT> data rows (headers kept). Ranges verified against
  //    the 2026-07-28 export: conflicts data = rows 2-27, unavailability = rows 2-23.
  [['Conflicts of Interest', 'A2:D27'], ['Ref Unavailable Games', 'A2:C23']]
    .forEach(function (t) {
      var sh = ss.getSheetByName(t[0]);
      var n = sh.getRange(t[1]).getValues()
                .filter(function (r) { return r.join('') !== ''; }).length;
      changes.push([t[0] + '!' + t[1], n + ' <PREVIOUS EVENT> data row(s)', '(cleared)']);
      if (!DRY_RUN) sh.getRange(t[1]).clearContent();
    });

  changes.forEach(function (c) {
    Logger.log((DRY_RUN ? '[DRY] ' : '[SET] ') + c[0] + '\n  from: ' + c[1] + '\n    to: ' + c[2]);
  });
  Logger.log(DRY_RUN
    ? 'DRY RUN complete — ' + changes.length + ' change(s) pending. Set DRY_RUN = false and re-run.'
    : 'DONE — ' + changes.length + ' change(s) written. Now open the sheet and "Allow access" on the IMPORTRANGE cells.');
}
