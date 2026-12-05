


input_file=$1
output_file="${input_file%.svg}.stl"

if [ ! -f $input_file ];then
	echo "$input_file not valid"
	exit
fi


blender -b --python-exit-code 1 --python laufabraud_stamp.py -- \
  $input_file \
  --base-color '#00ff00' \
  --blade-color '#000000' \
  --stl $output_file \
--root-mm 1.3 \
--detail-mm 0.6 \
--edge-mm 0.05 \


  #--blend stamp.blend
