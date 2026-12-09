/**
 * EYTC26 - WATER-CARRIER write v6b (Build 32b: FINALS DAY 3, GOLD MEDAL games EXCLUDED - Avery).
 * Writes DAY 3 ONLY. Paste over WaterCarriers.gs (NOT Appts), run waterWriteAll().
 */

var DRY_RUN = false;
var WATER_FILE_ID = "<WATER CARRIER ONLINE SHEET ID>";

var WATER_DATA = {"3": [[7, 2, "# Oren Challis"], [8, 2, "# Tobin Fairley"], [7, 3, "# Nora Braddock"], [8, 3, "# Umar Dalmore"], [7, 4, "# Orla Yardley"], [8, 4, "# Tunde Okaforo"], [7, 5, "# Wren Haldane"], [8, 5, "# Hollis Quiller"], [7, 6, "# Greer Ormsby"], [8, 6, "# Koa Arkwright"], [7, 7, "# Wade Foxcote"], [8, 7, "# Sol Bellingham"], [7, 8, "# Perry Zeller"], [8, 8, "# Ewan Grant Holloway"], [13, 2, "# Joost Van Der Berg"], [14, 2, "# Hesper Tallis"], [13, 3, "# Arlo Garrick"], [14, 3, "# Kai Thornbury"], [13, 4, "# Rafael Holt"], [14, 4, "# Jem Winslade"], [13, 5, "# Kian Vansittart"], [14, 5, "# Willa Kilbride"], [13, 6, "# Ellis Ashby"], [14, 6, "# Nell Westcott"], [13, 7, "# Leni Jarrow"], [14, 7, "# Fia Rochford"], [19, 3, "# Otto Whitlock"], [20, 3, "# Teo Grantley"], [19, 4, "# Vida Edgerton"], [20, 4, "# Ines Quenby"], [19, 5, "# Rafe Alderton"], [20, 5, "# Fenn Oakham"], [25, 3, "# Rowan Brantley"], [26, 3, "# Sol Bellingham"], [25, 4, "# Xan Glenrothes"], [26, 4, "# Greer Ormsby"], [25, 5, "# Nora Braddock"], [26, 5, "# Soren Blakemore"], [25, 6, "# Idris Vowles"], [26, 6, "# Joost Van Der Berg"], [25, 7, "# Ivo Tilbury"], [26, 7, "# Nico Iverson"], [31, 4, "# Leni Jarrow"], [32, 4, "# Vito Inchbald"], [31, 5, "# Gale Penrose"], [32, 5, "# Wren Haldane"], [31, 6, "# Oren Challis"], [32, 6, "# Lena Trevelyan"], [31, 7, "# Milo Varley"], [32, 7, "# Una Holcroft"], [37, 4, "# Isla Radcliffe"], [38, 4, "# Hugo Prestwick"], [37, 5, "# Rafe Alderton"], [38, 5, "# Tunde Okaforo"], [49, 2, "# Lotte Van Der Berg"], [50, 2, "# Gil Sandiford"]]};

function waterWriteAll() {
  var ss = SpreadsheetApp.openById(WATER_FILE_ID);
  var total = 0;
  for (var day in WATER_DATA) {
    var sh = ss.getSheetByName("Day " + day);
    if (!sh) { Logger.log("!! missing tab Day " + day); continue; }
    var t0 = String(sh.getRange(3, 1).getDisplayValue()).slice(0, 5);
    if (t0 !== "08:00") { throw new Error("Day " + day + ": layout changed (row 3 = " + t0 + ") - aborting."); }
    var cells = WATER_DATA[day];
    Logger.log("Day " + day + ": " + cells.length + " carrier cell(s)");
    if (!DRY_RUN) { for (var i = 0; i < cells.length; i++) { sh.getRange(cells[i][0], cells[i][1]).setValue(cells[i][2]); total++; } }
  }
  Logger.log(DRY_RUN ? "DRY RUN complete." : "WATER WRITE COMPLETE - " + total + " cell(s).");
}
