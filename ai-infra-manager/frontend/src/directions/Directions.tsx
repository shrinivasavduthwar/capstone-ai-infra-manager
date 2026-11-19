import { useParams } from "react-router-dom";

export default function Directions() {
  const { id } = useParams();
  return <div className="p-8">direction {id}</div>;
}
