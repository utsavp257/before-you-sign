from app.tracks import building, landlord, listing, neighborhood

# name -> async run(place, req). Order here = card order in the UI.
TRACKS = {
    "listing": listing.run,
    "building": building.run,
    "landlord": landlord.run,
    "neighborhood": neighborhood.run,
}
