"""An extracted roll call is held to the record's own tally sentence."""
from councilhound.extraction.roll_call import reconcile

PC = ["Phillip A. Niedzielski-Eichner", "Evelyn S. Spain", "Jeremy Hancock", "Candice Bennett",
      "Alyssa Batchelor-Causey", "Mary D. Cortina", "John A. Carter", "Chris Landgraf",
      "James Thomas", "Alis Wang", "Walter C. Clarke", "Timothy J. Sargeant"]
MAR_25 = ("Commissioner Carter's amendment to the main motion failed by a vote of 3-8-1. Chair "
          "Niedzielski-Eichner, Commissioners Sargeant, Spain, Hancock, Bennett, Clarke, Wang, and "
          "Batchelor-Causey voted in opposition. Commissioner Thomas abstained.")


def test_the_named_dissenters_win_over_the_model():
    # what production extracted: Hancock (who seconded) yes, Landgraf no
    model = {n: "no" for n in PC} | {"Jeremy Hancock": "yes", "Mary D. Cortina": "yes",
                                     "John A. Carter": "yes", "James Thomas": "abstain"}
    got = reconcile(model, MAR_25)
    assert got["Jeremy Hancock"] == "no" and got["Chris Landgraf"] == "yes"
    assert sorted(n for n, v in got.items() if v == "yes") == ["Chris Landgraf", "John A. Carter",
                                                              "Mary D. Cortina"]
    assert list(got.values()).count("no") == 8 and got["James Thomas"] == "abstain"


def test_absences_and_not_present():
    model = {n: "yes" for n in PC}
    got = reconcile(model, "The motion carried by a vote of 8-0. Commissioners Clarke and Thomas were "
                           "not present for the vote. Commissioners Carter and Hancock were absent "
                           "from the meeting.")
    assert [n for n, v in got.items() if v == "absent"] == ["Jeremy Hancock", "John A. Carter",
                                                            "James Thomas", "Walter C. Clarke"]


def test_board_wording_and_no_sentence():
    board = {"Jeffrey C. McKay": "yes", "Pat Herrity": "yes", "Dan Storck": "no", "Kathy L. Smith": "yes"}
    got = reconcile(board, "The motion carried by a vote of eight, Supervisor Herrity voting NAY, "
                           "Supervisor Smith being absent.")
    # one sentence, two kinds of exception: each name takes the phrase after it
    assert got["Pat Herrity"] == "no" and got["Dan Storck"] == "yes"
    assert got["Kathy L. Smith"] == "absent"
    assert reconcile(board, None) == board and reconcile(board, "Carried unanimously.") == board


def test_an_ambiguous_surname_is_left_to_the_model():
    two = {"Paul D. Thomas": "yes", "James Thomas": "abstain", "Alis Wang": "yes"}
    assert reconcile(two, "Commissioner Thomas abstained.") == two


def test_the_mover_before_the_tally_is_not_an_exception():
    model = {n: "yes" for n in PC}
    got = reconcile(model, "Commissioner Landgraf seconded the motion, which carried by a vote of 11-1, "
                           "Commissioner Wang voted in opposition.")
    assert got["Chris Landgraf"] == "yes" and got["Alis Wang"] == "no"
