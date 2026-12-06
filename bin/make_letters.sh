

LETTERS="AÁBDÐEÉFGHIÍJKLMNOÓPRSTUÚVXYÝÞÆÖ"

for LETTER in $LETTERS;do

	#LETTER="G"


	python3 chevron_letters.py $LETTER --mirror -o ../svg/letters/$LETTER.svg || { echo "unable to generate letter SVG" ; continue ; }
	./wrapper.sh ../svg/letters/$LETTER.svg || { echo "Unable to generate letter STL"; continue ; }

	echo "Finished $LETTER"

done
