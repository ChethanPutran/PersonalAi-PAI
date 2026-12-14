"""Long, many-step goals for measuring invented capability ids (ISS-0306).

A long plan is where the planning model drifts to an id that does not exist (`maps.find`). Each goal needs five or more
steps over several families. Used by test_invented_ids_live.py and by the measurement in the design doc.
"""

LONG_GOALS: tuple[tuple[str, str], ...] = (
    (
        "laptop",
        "Find coffee shops near Koramangala in Bangalore, get walking directions to the best one, save the top three with the route in a note called Coffee, and remind me tomorrow at 9am to go.",
    ),
    (
        "laptop",
        "Search the web for the latest stable Flutter release, read frontend/pubspec.yaml on my laptop, compare the two versions, write the result into a note called Flutter and create a checklist file of upgrade steps.",
    ),
    (
        "phone",
        "Check my phone's battery and storage, find my current location, look up pharmacies nearby, save the three closest in a note called Pharmacy and notify me if the battery is under 20 percent.",
    ),
    (
        "laptop",
        "Look up the weather news for Bangalore, search for restaurants near MG Road, calculate 18 percent tip on a 2450 rupee bill, and put all three in a note called Dinner.",
    ),
    (
        "server",
        "Check disk and memory on my server, list the five biggest processes, find the biggest folder under /var/log, and write a short report into a file called report.txt.",
    ),
    (
        "laptop",
        "Find the three most cited papers about diffusion models, save their titles in a note called Papers, and schedule a reminder every Monday at 10am to read one.",
    ),
    (
        "phone",
        "Search nearby cafes, get directions to the first one, estimate the travel time by car, and set a reminder 30 minutes before I should leave for 6pm.",
    ),
    (
        "laptop",
        "List the files in my Downloads folder, find the largest one, show its size, and write the listing into a note called Downloads.",
    ),
    (
        "laptop",
        "Search the web for the best budget laptops this year, summarize the top results, save the summary in a note called Laptops and tell me the current time in Tokyo.",
    ),
    (
        "laptop",
        "Look up the distance from Bangalore to Mysore, the driving time, and three places to eat on the way, then save everything in a note called Mysore trip.",
    ),
    (
        "server",
        "Show me the git status and last five commits of my repository on the server, check disk usage, and save a summary to a file named status.md.",
    ),
    (
        "laptop",
        "Find gyms near Indiranagar, get the opening details of the closest, convert 5 km to miles, and save it all in a note called Gym.",
    ),
    (
        "phone",
        "Take a photo, describe what is in it, save the description in a note called Photo and remind me tomorrow to print it.",
    ),
    (
        "laptop",
        "Search the web for the Python 3.13 release notes, summarize the main changes, write them to a file called py313.md in Documents and add a note listing the file name.",
    ),
    (
        "laptop",
        "What time is it in New York and in London, how many hours apart are they, and save both times in a note called Time zones.",
    ),
    (
        "laptop",
        "Find bookstores near Church Street, search the web for the best-selling novel this month, save both results in a note called Books and set a reminder for Saturday at 11am.",
    ),
    (
        "server",
        "Check which docker containers are running on my server, show the logs of the first one, check memory usage, and save a summary in a file called containers.txt.",
    ),
    (
        "laptop",
        "Search for hospitals near Whitefield, get directions to the nearest, calculate the distance in miles and save the three nearest with phone numbers in a note called Hospitals.",
    ),
    (
        "laptop",
        "Read the file notes.txt in my Documents folder, summarize it, search the web for the main topic, and save the summary and one link in a note called Research.",
    ),
    (
        "phone",
        "Find my location, look up the weather there, search for a nearby park, get directions on foot, and notify me when it is time to leave at 5pm.",
    ),
    (
        "laptop",
        "Search the web for three tutorials about Rust, save their titles and links in a note called Rust, and schedule a daily reminder at 8pm to study.",
    ),
    (
        "laptop",
        "Compare the prices of two flights from Bangalore to Delhi found on the web, calculate the difference, save the cheaper one in a note called Flights and remind me tomorrow to book.",
    ),
    (
        "server",
        "List the top processes by memory on my server, check network connectivity, check disk free space, and write all three results to a file named health.txt.",
    ),
    (
        "laptop",
        "Find ATMs near Jayanagar, get directions to the closest one, estimate the walking time, and save the answer in a note called ATM.",
    ),
)
