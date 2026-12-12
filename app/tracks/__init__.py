"""FROZEN (owner: Utsav). Every lane is already registered; don't edit this file.

name -> async run(place, req). Order here = card order in the UI.
"""
from app.tracks import building, commute, landlord, listing, neighborhood, rights

TRACKS = {
    "building": building.run,      # lane 1
    "landlord": landlord.run,      # lane 2
    "rights": rights.run,          # lane 3
    "listing": listing.run,        # lane 3 (only shows when a listing is given)
    "commute": commute.run,        # lane 4
    "neighborhood": neighborhood.run,  # lane 4 (lane 5 owns the UI + verdict)
}
