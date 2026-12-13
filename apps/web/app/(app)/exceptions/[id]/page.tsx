import ExceptionDetail from "@/components/ExceptionDetail";

export default async function ExceptionPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <ExceptionDetail exceptionId={id} />;
}
