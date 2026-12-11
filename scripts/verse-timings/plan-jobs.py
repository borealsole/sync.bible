"""
Split the recordings in scripts/verse-timings/run.json into GitHub Actions
jobs of whole books with roughly equal numbers of verses, skipping books
already fully timed in public/audio-timings/openbible. Prints the job matrix
as JSON, e.g. {"include": [{"version": "BSB", "folder": "souer", "books": "Gen,Exo"}, ...]}.
"""

import json
import os
import sys

sys.path.insert( 0, os.path.dirname( __file__ ) )
from align import BOOKS  # noqa: E402

run = json.load( open( 'scripts/verse-timings/run.json' ) )
jobs = []
for recording in run[ 'recordings' ]:
	bible = json.load( open( f"public/bibles/{ recording[ 'version' ] }.json", encoding='utf-8' ) )[ 'books' ]
	todo = []
	for name, code in BOOKS:
		path = f"public/audio-timings/openbible/{ recording[ 'folder' ] }/{ code }.json"
		done = json.load( open( path ) ) if os.path.exists( path ) else []
		if len( done ) < len( bible[ name ] ) or any( chapter is None for chapter in done ):
			todo.append( ( code, sum( len( c ) for c in bible[ name ] ) ) )
	total = sum( size for _, size in todo )
	target = total / run.get( 'jobs_per_recording', 16 )
	chunk, size = [], 0
	for code, verses in todo:
		if chunk and size + verses / 2 > target:
			jobs.append( { **recording, 'books': ','.join( chunk ) } )
			chunk, size = [], 0
		chunk.append( code )
		size += verses
	if chunk:
		jobs.append( { **recording, 'books': ','.join( chunk ) } )
print( json.dumps( { 'include': jobs } ) )
